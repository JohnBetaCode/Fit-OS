"""Coach IA (design §8). Loop manual de tools con hilos solo-añadir: `system` y `tools` congelados; los mensajes
de un hilo se guardan tal como se enviaron/recibieron y se reenvían idénticos (preserved thinking + caché).
El contexto dinámico va como mensaje `role: system` después del mensaje del usuario, nunca en `system`."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import uuid
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, select

from ..body import service as body
from ..core.db import session_scope
from ..core.models import ChatMessage, ChatThread, PlannedItem, PlannedSession
from ..core.timeutil import fmt_date, local_today, utcnow
from ..i18n import _, lang
from ..training import service as tr
from . import llm as llm_mod
from . import tools
from .prompts import ADJUST_PROMPTS, SYSTEM_PROMPTS
from .tools import TOOLS, ToolError

log = logging.getLogger("fitos.coach")

MAX_ITER = 6
MAX_PICTURES = 20  # images resent per conversation: every turn carries them all, and requests cap at 32 MB
WA_MAX_CHARS = 1500


def _system_blocks() -> list[dict]:
    """The frozen prompt of the current language (tools are the same in both)."""
    return [{"type": "text", "text": SYSTEM_PROMPTS[lang()], "cache_control": {"type": "ephemeral"}}]


def _block_dict(b: Any) -> dict:
    if isinstance(b, dict):
        return b
    return b.model_dump(mode="json", exclude_none=True)


def _thread_for(db, channel: str, thread_id: int | None) -> ChatThread:
    if thread_id:
        t = db.get(ChatThread, thread_id)
        if t:
            return t
    if channel == "wa":
        t = db.scalar(select(ChatThread).where(ChatThread.channel == "wa", ChatThread.day == local_today(),
                                               ChatThread.closed_at.is_(None)).order_by(ChatThread.id.desc()).limit(1))
        if t:
            return t
    t = ChatThread(channel=channel, day=local_today(), title=None)
    db.add(t)
    db.flush()
    return t


def _append(db, thread: ChatThread, role: str, content: Any, visible: str | None = None) -> None:
    seq = (db.scalar(select(func.max(ChatMessage.seq)).where(ChatMessage.thread_id == thread.id)) or 0) + 1
    db.add(ChatMessage(thread_id=thread.id, seq=seq, role=role, content=content, visible_text=visible))
    db.flush()


def _expand(db, block: dict) -> dict:
    """A stored picture reference becomes the image the API reads; the same bytes every time (the copy is cached on
    disk), so the resent history stays identical. A deleted or unreadable picture becomes a fixed text."""
    from ..body import photos
    from ..core.models import ProgressPhoto

    pid = block["source"].get("photo_id")
    ph = db.get(ProgressPhoto, pid) if isinstance(pid, int) else None
    if ph is None:
        return {"type": "text", "text": _("(imagen #{id} borrada)", id=pid)}
    data = photos.llm_jpeg(ph)
    if not data:
        return {"type": "text", "text": _("(no pude abrir la imagen #{id})", id=pid)}
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.b64encode(data).decode("ascii")}}


def _is_photo_ref(b: Any) -> bool:
    return isinstance(b, dict) and b.get("type") == "image" and (b.get("source") or {}).get("type") == "fitos_photo"


def _history(db, thread: ChatThread) -> list[dict]:
    rows = db.scalars(select(ChatMessage).where(ChatMessage.thread_id == thread.id).order_by(ChatMessage.seq)).all()
    out = []
    for m in rows:
        content = m.content
        if m.role == "user" and isinstance(content, list) and any(_is_photo_ref(b) for b in content):
            content = [_expand(db, b) if _is_photo_ref(b) else b for b in content]
        out.append({"role": m.role, "content": content})
    return out


def _ficha(db, channel: str = "wa", outcome: str | None = None, thread_id: int | None = None) -> str:
    """Contexto del momento (va como mensaje system tras el mensaje del usuario). `outcome`: what the person's
    last yes/no did (`pending.take_outcome`), told once."""
    p = body.get_profile(db)
    w = body.latest_metric(db)
    plan = tr.plan_for(db, local_today())
    ws = tr.active_session(db)
    lines = [_("Fecha: {date} ({iso}).", date=fmt_date(local_today()), iso=local_today().isoformat()),
             _("Usuario: {sex}, {age} años, {height} cm, {kg} kg, nivel {level}, objetivo {goal}, {days} días/semana.",
               sex=p.sex, age=body.age(p), height=p.height_cm or "?", kg=w.value if w else "?", level=p.experience,
               goal=p.primary_goal, days=p.days_per_week)]
    if plan:
        lines.append(_("Plan de hoy: {focus} ({status}), {n} ejercicios.", focus=_(plan.focus_label),
                       status=plan.status, n=len(plan.items)))
    if ws:
        cur = tr.current_item(db, ws)
        cur_txt = f"{cur.exercise.display_name} (planned_item_id {cur.id})" if cur else _("ninguno")
        lines.append(_("Sesión activa ({state}); ejercicio actual: {cur}; {n} sets hechos.", state=ws.state,
                       cur=cur_txt, n=len(ws.sets)))
    else:
        lines.append(_("No hay sesión activa."))
    from . import pending

    if outcome:
        lines.append(outcome)
    p = pending.mine(db, channel, thread_id)  # only this chat's: a yes typed here can only answer one made here
    if p:
        lines.append(_("Propuesta pendiente, espera sí/no: {items}.", items="; ".join(c["summary"] for c in p["calls"])))
    else:
        lines.append(_("Nada pendiente de confirmación."))
    return _("Contexto actual (lo agrega el sistema, no el usuario):") + "\n" + "\n".join(lines)


def _dry_run(calls: list[dict]) -> None:
    """Run `calls` in a session that is always rolled back (raises what the first failing one raises)."""
    from ..core.db import session_factory

    s = session_factory()()
    try:
        for call in calls:
            tools.run(s, call["name"], call["args"], actor="llm")
        s.flush()
    finally:
        s.rollback()
        s.close()


def _still_valid(earlier: list[dict]) -> tuple[list[dict], list[tuple[dict, str]]]:
    """The pending calls that still apply in order, and the ones that don't any more (with why): a change that
    can't happen now (the plan it moves already started) must not block the next one."""
    try:
        _dry_run(earlier)
        return earlier, []
    except Exception:  # noqa: BLE001 - find which ones, below
        pass
    kept: list[dict] = []
    gone: list[tuple[dict, str]] = []
    for call in earlier:
        try:
            _dry_run([*kept, call])
            kept.append(call)
        except ToolError as e:
            gone.append((call, str(e)))
        except Exception as e:  # noqa: BLE001
            log.exception("dry run of pending %s failed", call["name"])
            gone.append((call, type(e).__name__))
    return kept, gone


def _propose(name: str, args: dict, channel: str, thread_id: int, turn_id: str) -> tuple[str, bool]:
    """A change asked in a chat: validate it with a dry run that is always rolled back, then add it to the
    pending proposal. The person's yes runs them all (coach/pending.py)."""
    from ..core.db import session_factory
    from . import pending

    with session_scope() as db:
        earlier = pending.calls(db, channel, thread_id)
    same = next((c for c in earlier if c["name"] == name and c["args"] == (args or {})
                 and c.get("turn") != turn_id), None)
    if same is not None:  # proposed again in a later turn (the model forgot): already on the list, once
        return _("PENDIENTE de confirmación: {summary}. La app le pide sí/no al final de tu respuesta; no digas que ya está hecho.",
                 summary=same["summary"]), False
    earlier, gone = _still_valid(earlier)
    note = ""
    if gone:
        with session_scope() as db:
            pending.drop(db, channel, [c for c, _e in gone])
        note = " " + _("(Quité de lo pendiente lo que ya no se puede: {items}.)",
                       items="; ".join(f"{c['summary']} — {e}" for c, e in gone))
    s = session_factory()()
    try:
        for call in earlier:  # the pending changes first: this one is checked and described on top of them
            tools.run(s, call["name"], call["args"], actor="llm")
        s.flush()
        summary = tools.summarize(s, name, args or {})
        tools.run(s, name, args or {}, actor="llm")
    except ToolError as e:
        return f"Error: {e}{note}", True
    except Exception as e:  # noqa: BLE001
        log.exception("dry run of %s failed", name)
        return _("Error interno en {name}: {error}", name=name, error=type(e).__name__), True
    finally:
        s.rollback()
        s.close()
    with session_scope() as db:
        pending.add(db, channel, thread_id, turn_id, name, args or {}, summary)
    return _("PENDIENTE de confirmación: {summary}. La app le pide sí/no al final de tu respuesta; no digas que ya está hecho.",
             summary=summary) + note, False


def _run_tool(name: str, args: dict) -> tuple[str, bool]:
    try:
        with session_scope() as db:
            out = tools.run(db, name, args or {}, actor="llm")
        return json.dumps(out, ensure_ascii=False, default=str)[:20000], False
    except ToolError as e:
        return f"Error: {e}", True
    except Exception as e:  # noqa: BLE001
        log.exception("tool %s falló", name)
        return _("Error interno en {name}: {error}", name=name, error=type(e).__name__), True


async def coach_reply(text: str, channel: str = "wa", thread_id: int | None = None) -> str | None:
    """Un turno del coach. Devuelve el texto final o None si el LLM no está disponible (modo determinista)."""
    return (await coach_turn(text, channel, thread_id))[0]


def failure_text() -> str:
    return _("Ahora mismo no puedo pensar (falló la llamada a Claude). Los comandos siguen funcionando.")


def _failed_turn(tid: int) -> tuple[str, bool]:
    failed = failure_text()
    # close the turn in the thread (append-only): a user + system pair with no answer would make the
    # next request invalid (a mid-conversation system message must be last or followed by the assistant)
    with session_scope() as db:
        _append(db, db.get(ChatThread, tid), "assistant", [{"type": "text", "text": failed}], visible=failed)
    return failed, True


def _pictures_in(db, thread: ChatThread) -> int:
    rows = db.scalars(select(ChatMessage.content).where(ChatMessage.thread_id == thread.id,
                                                        ChatMessage.role == "user")).all()
    return sum(1 for c in rows if isinstance(c, list) for b in c if _is_photo_ref(b))


def _user_content(text: str, photo_ids: list[int], room: int = MAX_PICTURES) -> tuple[list[dict], str]:
    """What a turn stores: a reference per picture (expanded when sent) plus a line naming it, and what the
    Coach page shows. Past `room` pictures in the conversation, a picture is only named (stored as text for
    good, so what was already sent never changes)."""
    if not photo_ids:
        return [{"type": "text", "text": text}], text
    content: list[dict] = []
    caption = text.strip()
    for i, pid in enumerate(photo_ids):
        if i >= room:
            content.append({"type": "text", "text": _(
                "[foto #{id}] (no la puedo ver: esta conversación ya tiene {n} imágenes) {caption}",
                id=pid, n=MAX_PICTURES, caption=caption).rstrip()})
            continue
        content.append({"type": "image", "source": {"type": "fitos_photo", "photo_id": pid}})
        content.append({"type": "text", "text": _("[foto #{id}] {caption}", id=pid, caption=caption) if caption
                        else _("[foto #{id}] (sin texto)", id=pid)})
    return content, ("📷 " + caption) if caption else "📷"


async def coach_turn(text: str, channel: str = "wa", thread_id: int | None = None,
                     photo_ids: list[int] | None = None) -> tuple[str | None, bool]:
    """A coach turn, optionally carrying pictures: (reply, failed). (None, False) when the coach is unavailable;
    a refusal or a failed call gives (message, True), so a caller can fall back."""
    if not llm_mod.available():
        return None, False
    client = llm_mod.get_llm()
    from . import pending

    with session_scope() as db:
        outcome = pending.take_outcome(db, channel)
        thread = _thread_for(db, channel, thread_id)
        room = max(0, MAX_PICTURES - _pictures_in(db, thread))
        if channel == "wa" and photo_ids and room < len(photo_ids):  # the day's conversation is full of pictures:
            thread.closed_at = utcnow()  # a fresh one sees this picture (and can file it)
            thread = _thread_for(db, channel, None)
            room = MAX_PICTURES
        tid = thread.id
        content, visible = _user_content(text, list(photo_ids or []), room)
        _append(db, thread, "user", content, visible=visible)
        _append(db, thread, "system", _ficha(db, channel, outcome, tid))
        messages = _history(db, thread)

    final_text = ""
    turn_id = uuid.uuid4().hex
    for i in range(MAX_ITER + 1):
        kw: dict[str, Any] = dict(model=llm_mod.config()["model"], system=_system_blocks(), tools=TOOLS, messages=messages,
                                  max_tokens=4000, effort="low")
        if i == MAX_ITER:
            kw["tool_choice"] = {"type": "none"}
        try:
            resp = await client.chat("coach_" + channel, **kw)
        except Exception as e:  # noqa: BLE001
            if i == 0 and channel == "wa" and len(messages) > 2 and getattr(e, "status_code", None) == 400:
                # the day's history was refused (an edited prefix: a deleted picture, a new prompt after a
                # deploy, a turn cut short by a restart): close that thread and run this turn in a fresh one
                log.warning("coach history refused (%s: %s); starting a fresh thread", type(e).__name__, e)
                with session_scope() as db:
                    db.get(ChatThread, tid).closed_at = utcnow()
                    thread = _thread_for(db, channel, None)
                    tid = thread.id
                    content, visible = _user_content(text, list(photo_ids or []))  # a fresh one has room
                    _append(db, thread, "user", content, visible=visible)
                    _append(db, thread, "system", _ficha(db, channel, outcome, tid))
                    messages = _history(db, thread)
                kw["messages"] = messages
                try:
                    resp = await client.chat("coach_" + channel, **kw)
                except Exception:  # noqa: BLE001
                    log.exception("llamada al coach falló también en un hilo nuevo")
                    return _failed_turn(tid)
            else:
                log.exception("llamada al coach falló")
                return _failed_turn(tid)
        if resp.stop_reason == "refusal":
            refused = _("Eso no lo puedo responder. Pregúntame sobre tu entrenamiento, tu plan o tus exámenes.")
            with session_scope() as db:  # closes the turn, as above
                _append(db, db.get(ChatThread, tid), "assistant", [{"type": "text", "text": refused}], visible=refused)
            return refused, True
        content = [_block_dict(b) for b in resp.content]
        with session_scope() as db:
            _append(db, db.get(ChatThread, tid), "assistant", content,
                    visible="".join(b.get("text", "") for b in content if b.get("type") == "text") or None)
        messages.append({"role": "assistant", "content": content})
        final_text = "".join(b.get("text", "") for b in content if b.get("type") == "text").strip()
        if resp.stop_reason == "max_tokens":
            return _with_pending((final_text or _("Me extendí demasiado."))[:WA_MAX_CHARS], channel, tid), False
        uses = [b for b in content if b.get("type") == "tool_use"]
        if resp.stop_reason != "tool_use" or not uses:
            break
        results = []
        for u in uses:
            if tools.KINDS.get(u["name"]) == "change" and channel in ("wa", "web"):
                out, is_err = _propose(u["name"], u.get("input") or {}, channel, tid, turn_id)
            else:
                out, is_err = _run_tool(u["name"], u.get("input") or {})
            r = {"type": "tool_result", "tool_use_id": u["id"], "content": out}
            if is_err:
                r["is_error"] = True
            results.append(r)
        with session_scope() as db:
            _append(db, db.get(ChatThread, tid), "user", results)
        messages.append({"role": "user", "content": results})
    if channel == "wa" and len(final_text) > WA_MAX_CHARS:
        final_text = final_text[:WA_MAX_CHARS].rsplit("\n", 1)[0] + "\n…"
    return _with_pending(final_text, channel, tid) or None, False


def _with_pending(text: str, channel: str, thread_id: int | None) -> str:
    """The reply as sent: the model's words plus, while changes wait, the code's list of them (only here, never in
    the stored thread), which arms them for a yes."""
    from . import pending

    with session_scope() as db:
        line = pending.pending_line(db, channel, thread_id)
        if not line:
            return text
        pending.arm(db, channel, thread_id)
    return f"{text}\n\n{line}" if text else line


# ── Ajuste del plan del día (una llamada, salida estructurada) ──────────────


class Swap(BaseModel):
    planned_item_id: int
    new_exercise_id: str
    reason: str


class PlanAdjust(BaseModel):
    rationale: str
    swaps: list[Swap]


ADJUST_PROMPT = ADJUST_PROMPTS["es"]  # kept for existing imports; `adjust_plan` uses the current language


def plan_context(db, plan: PlannedSession) -> tuple[str, dict[int, set[str]]]:
    """Texto de contexto para el ajuste + alternativas permitidas por ítem (ids)."""
    from datetime import timedelta  # noqa: PLC0415

    from ..coach.tools import get_recent_sessions  # noqa: PLC0415
    from ..training import metrics as m  # noqa: PLC0415

    p = body.get_profile(db)
    today = local_today()
    week = m.weekly_hard_sets_by_muscle(db, today - timedelta(days=today.weekday()))
    lines = [_ficha(db),
             _("Lesiones: {injuries}. Notas: {notes}", injuries=body.active_injuries(p) or _("ninguna"),
               notes=f"{p.goal_notes or '-'} {p.coach_notes or ''}"),
             _("Sets duros por músculo esta semana: {sets}", sets=json.dumps({k: round(v, 1) for k, v in week.items()})),
             _("Últimos 14 días: {sessions}",
               sessions=json.dumps(get_recent_sessions(db, {"days": 14}), ensure_ascii=False)),
             _("Plan candidato: {focus}", focus=_(plan.focus_label))]
    allowed: dict[int, set[str]] = {}
    for it in plan.items:
        alts = tr.alternatives(db, None, it, limit=3)
        allowed[it.id] = {e.id for e, _ in alts}
        alt_txt = "; ".join(f"{e.id}={e.display_name}" for e, _ in alts)
        lines.append(f"- planned_item_id {it.id}: {it.exercise.display_name} {it.sets}x{it.rep_min}-{it.rep_max} "
                     f"@{it.target_weight_kg or '?'} kg | "
                     + _("alternativas: {alts}", alts=alt_txt or _("ninguna")))
    return "\n".join(lines), allowed


async def adjust_plan(plan_id: int, timeout_s: float = 45.0) -> None:
    """Pule el plan candidato con el LLM. Si no hay LLM, falla o tarda: el plan queda tal cual (siempre llega)."""
    if not llm_mod.available():
        return
    with session_scope() as db:
        plan = db.get(PlannedSession, plan_id)
        if plan is None:
            return
        context, allowed = plan_context(db, plan)
    try:
        resp = await asyncio.wait_for(llm_mod.get_llm().parse(
            "plan_adjust", PlanAdjust, model=llm_mod.config()["model"], effort="medium", max_tokens=8000,
            messages=[{"role": "user", "content": ADJUST_PROMPTS[lang()].format(context=context)}],
        ), timeout=timeout_s)
    except Exception:  # noqa: BLE001
        log.warning("ajuste del plan con LLM falló; se envía el plan determinista", exc_info=True)
        return
    adj = getattr(resp, "parsed_output", None)
    if resp.stop_reason == "refusal" or adj is None:
        return
    with session_scope() as db:
        plan = db.get(PlannedSession, plan_id)
        plan.rationale = adj.rationale[:400]
        from ..core.models import Exercise  # noqa: PLC0415

        for sw in adj.swaps[:2]:
            item = db.get(PlannedItem, sw.planned_item_id)
            if item is None or item.planned_session_id != plan_id or sw.new_exercise_id not in allowed.get(item.id, ()):
                continue
            ex = db.get(Exercise, sw.new_exercise_id)
            if ex:
                tr.swap_item(db, None, item, ex, "coach", actor="llm")
                item.note = sw.reason[:200]
        plan.source = "llm"
