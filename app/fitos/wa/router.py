"""Despacho de los mensajes del grupo. Las rutas solo deciden a quién le toca; la lógica vive en
`session_flow` (entrenos) y `coach` (texto libre)."""

from __future__ import annotations

import asyncio
import logging
import re
import unicodedata

from ..core.db import session_scope
from ..core.models import WaMessage
from ..core.settings import get_settings
from ..i18n import _
from .outbox import enqueue_text

log = logging.getLogger("fitos.wa.router")


def norm(text: str) -> str:
    """Minúsculas, sin tildes, espacios colapsados."""
    t = unicodedata.normalize("NFKD", text or "")
    t = "".join(c for c in t if not unicodedata.combining(c))
    return " ".join(t.lower().split())


HELP_WORDS = {"ayuda", "help", "?", "comandos", "commands", "menu"}


def help_text() -> str:
    """Command list in the current language (commands work in both languages anyway)."""
    return "\n".join([
        "*Fit-OS* 💪",
        _("• *hoy* — el plan de hoy · *2* otro lugar · *3* otro enfoque · *4* descanso"),
        _("• *1* — empezar · durante la sesión: *10x40* (reps x kg), *ocupada*, *otra*, *salta*, *video*, *fin*"),
        _("• en la sesión también: *listo* (siguiente ejercicio), *como* (técnica), *+1* (un set más)"),
        _("• *borra* (último set), *corrige 8x40*, *no tengo barra* (cambio por equipo)"),
        _("• *estado* — dónde va la sesión"),
        _("• *peso 80.5* — registrar peso corporal · *cintura 84, pecho 102* — medidas"),
        _photo_help(),
        _("• *enfermo*, *de viaje*, *lesionado* — marca el día (pausa el plan) · *ya estoy bien*"),
        _("• *debo terminar* — cierra la sesión aunque falten ejercicios"),
        _("• cualquier otra cosa — hablas con el coach"),
    ])


def _photo_help() -> str:
    from ..coach import llm as llm_mod

    if llm_mod.available():
        return _("• una foto — el coach la lee: comida (estima calorías), tu cuerpo, una máquina (*agrégala con 40 "
                 "kg*); con *progreso* va directo a fotos de progreso")
    return _("• una foto sin texto (o con *progreso*) — foto de progreso")


RE_MEASURE = re.compile(r"(body ?fat|[a-z]+)\s*:?\s*(\d{1,3}(?:[.,]\d+)?)\s*(?:cm|%)?")


SICK = {"enfermo", "enferma", "estoy enfermo", "estoy enferma", "hoy enfermo", "hoy enferma", "me siento enfermo",
        "me siento enferma", "me enferme", "gripa", "tengo gripa", "sick", "im sick", "i'm sick", "i am sick",
        "sick today", "feeling sick", "ill", "i'm ill", "im ill", "got sick", "i got sick"}
TRAVEL = {"de viaje", "viajando", "estoy de viaje", "hoy viajo", "travel", "traveling", "travelling",
          "on a trip", "i'm traveling", "im traveling"}
INJURED = {"lesionado", "lesionada", "estoy lesionado", "estoy lesionada", "injured", "i'm injured", "im injured"}
BETTER = {"ya estoy bien", "estoy mejor", "ya me siento bien", "recuperado", "recuperada", "me recupere",
          "ya volvi", "better", "i'm better", "im better", "feeling better", "recovered", "i'm back", "im back"}


def _mark_day(db, kind: str) -> str:
    from ..body import days
    from ..core.timeutil import local_today
    from ..training import service as tr

    today = local_today()
    days.mark(db, today, kind)
    if kind == "sick":
        n = days.streak(db, "sick", today)
        txt = _("🤒 Anotado: hoy enfermo.") + (" " + _("Van {n} días seguidos.", n=n) if n > 1 else "") + " " + _(
            "El plan de hoy queda en pausa; descansa e hidrátate. Cuando estés mejor escribe *ya estoy bien*.")
    elif kind == "travel":
        txt = _("✈️ Anotado: hoy de viaje. El plan de hoy queda en pausa; la rotación sigue donde iba.")
    else:
        txt = _("🩹 Anotado: hoy lesionado. Marca la zona en Perfil → lesiones para que el plan la evite.")
    if tr.active_session(db):
        txt += "\n" + _("Tienes una sesión abierta: escribe *debo terminar* para cerrarla.")
    return txt


def _better(db) -> str:
    from ..body import days, injuries
    from ..body.service import get_profile
    from ..core.timeutil import local_today

    if days.recently(db, "sick", days=7) is None and days.streak(db, "sick") == 0:
        asked = injuries.due(get_profile(db), local_today())  # only what the morning message asked about
        if not asked:
            return _("¡Bien! 💪")
        injuries.answer(db, {d.area for d in asked}, still=False, today=local_today())
        return _("¡Bien! 💪 Ya desmarqué la molestia: {areas}. Vuelve con cargas suaves en lo que la mueva.",
                 areas=", ".join(d.label for d in asked))
    return _("¡Qué bueno! 💪 La primera sesión de vuelta baja ~10 % las cargas y deja 3 en reserva; "
             "si algo se siente raro, para.")


def parse_measurements(n: str) -> list[tuple[str, float]]:
    """`cintura 84, pecho 102.5` → [("waist_cm", 84.0), ("chest_cm", 102.5)]. The whole message must be
    measurements (so a set like `10x40` never matches)."""
    from ..body.service import MEASURE_WORDS

    out, rest = [], n
    for m in RE_MEASURE.finditer(n):
        kind = MEASURE_WORDS.get(m.group(1))
        if kind is None:
            return []
        out.append((kind, float(m.group(2).replace(",", "."))))
        rest = rest.replace(m.group(0), " ", 1)
    leftover = re.sub(r"\b(?:y|and)\b|[,;&+]", " ", rest).strip()
    return out if out and not leftover else []


def _log_measurements(db, items: list[tuple[str, float]]) -> str:
    from ..body import service as body
    from .cards import fmt_w

    parts, bad = [], []
    for kind, value in items:
        prev = body.latest_metric(db, kind)
        try:
            body.log_metric(db, kind, value)
        except ValueError:
            bad.append(f"{body.metric_label(kind).lower()} {fmt_w(value)}")
            continue
        unit = body.METRIC_UNITS.get(kind, "")
        txt = f"{body.metric_label(kind).lower()} {fmt_w(value)} {unit}"
        if prev is not None and prev.measured_on != body.local_today():
            d = round(value - prev.value, 1)
            txt += f" ({'+' if d > 0 else ''}{fmt_w(d)})"
        parts.append(txt)
    out = _("📏 Anotado: {items}", items=", ".join(parts)) if parts else ""
    if bad:
        out += ("\n" if out else "") + _("Esto no parece real: {items}", items=", ".join(bad))
    return out


def _unknown_media() -> str:
    return _("Guardo fotos de progreso (sin texto o con *progreso*) y de comidas (con *comida*).")


def _unsorted() -> str:
    return _("No pude clasificar la foto (falló el coach). Reenvíala con *comida* o *progreso*.")


def _no_download() -> str:
    return _("No pude bajar la foto: WhatsApp/WAHA no la descargó. Súbela en Progreso.")


def _caption_rule(caption: str) -> tuple[str, str | None, str | None] | None:
    """The caption rule without the coach: (kind, pose, note); None when it is neither a meal (comida,
    almuerzo...) nor a progress photo (no caption, a progress word, a pose word: frente/perfil/espalda)."""
    from ..body import photos

    words = photos.clean_words(norm(caption))
    kind, pose = photos.caption_kind(words)
    if kind == "meal":
        return kind, pose, caption.strip() or None
    if not words or words in photos.PHOTO_WORDS or all(t in photos.POSE_WORDS for t in words.split()):
        return kind, pose, None
    first = words.split(" ", 1)
    if first[0] in photos.PHOTO_WORDS and len(first) > 1:
        return kind, pose, caption.strip().split(None, 1)[-1]
    if photos.stays_local(words):  # a progress word elsewhere ("mi progreso"): still a progress photo
        return kind, pose, caption.strip()
    return None


async def _download(media: dict) -> tuple[bytes, str] | str:
    """The picture's bytes and type, or the outcome after telling the group why not."""
    from .client import WahaError, get_client

    mt = (media.get("mimetype") or "").lower()
    if not media.get("url"):
        with session_scope() as db:
            enqueue_text(db, _no_download(), handler="photo")
        return "photo_failed"
    if mt and not mt.startswith("image/"):
        with session_scope() as db:
            enqueue_text(db, _unknown_media(), handler="media")
        return "media_unknown"
    try:
        data, ctype = await get_client().download(media["url"])
    except WahaError as e:
        log.warning("photo download failed: %s", e)
        with session_scope() as db:
            enqueue_text(db, _no_download(), handler="photo")
        return "photo_failed"
    return data, mt or ctype


def _filed_text(db, kind: str) -> str:
    from ..body import photos
    from ..core.timeutil import local_today

    n = photos.count_since(db, local_today().replace(day=1), kind=kind)
    base = get_settings().portal_base_url.rstrip("/")
    text = (_("🍽️ Comida guardada ({n} este mes).", n=n) if kind == "meal"
            else _("📸 Foto de progreso guardada ({n} este mes).", n=n))
    place = "nutricion#comidas" if kind == "meal" else "progreso#fotos"
    return text + (f" {base}/{place}" if base else "")


async def handle_media(msg_id: int, caption: str, media: dict, wa_id: str | None) -> str:
    """An image in the group. With the coach on, it goes to the coach (it files food, body photos and machines),
    unless the caption marks a progress photo. With the coach off or failing, the caption decides: a meal word →
    a meal, no caption or a progress/pose word → a progress photo, anything else is not kept."""
    from ..body import photos
    from ..coach import llm as llm_mod

    if not photos.stays_local(norm(caption)) and llm_mod.available():
        return await _media_to_coach(caption, media, wa_id)
    rule = _caption_rule(caption)
    if rule is None:
        with session_scope() as db:
            enqueue_text(db, _unknown_media(), handler="media")
        return "media_unknown"
    got = await _download(media)
    if isinstance(got, str):
        return got
    kind, pose, note = rule
    with session_scope() as db:
        try:
            photos.save(db, got[0], got[1], note=note, source="wa", wa_id=wa_id, kind=kind, pose=pose)
        except ValueError as e:
            enqueue_text(db, str(e), handler="photo")
            return "photo_failed"
        enqueue_text(db, _filed_text(db, kind), handler="photo")
    return "photo"


async def _media_to_coach(caption: str, media: dict, wa_id: str | None) -> str:
    """Keep the picture unfiled (inbox), let the coach file it and answer; if the coach fails, the caption
    rule files it, and a picture with no caption is dropped with a message asking to send it again."""
    from ..body import photos
    from ..coach import agent, pending
    from ..core.models import ProgressPhoto

    pending.disarm("wa")  # a picture instead of a yes/no: changes still wait, as for text
    got = await _download(media)
    if isinstance(got, str):
        return got
    with session_scope() as db:
        try:
            ph = photos.save(db, got[0], got[1], note=caption.strip() or None, source="wa", wa_id=wa_id,
                             kind="inbox")
        except ValueError as e:
            enqueue_text(db, str(e), handler="photo")
            return "photo_failed"
        db.flush()
        pid = ph.id
        db.expunge(ph)
    await asyncio.to_thread(photos.llm_jpeg, ph)  # ffmpeg off the event loop and outside any transaction
    try:
        reply, failed = await agent.coach_turn(caption, channel="wa", photo_ids=[pid])
    except Exception:  # noqa: BLE001 — whatever breaks, the picture is filed below and the person told
        log.exception("coach turn with a picture failed")
        reply, failed = agent.failure_text(), True
    with session_scope() as db:
        if reply:
            enqueue_text(db, reply, handler="coach")
        ph = db.get(ProgressPhoto, pid)
        if ph is not None and ph.kind != "inbox":
            if not reply:  # the coach filed it without a word: still say where it went
                enqueue_text(db, _filed_text(db, ph.kind), handler="photo")
            return "coach"
        if (reply and not failed) or ph is None:
            return "coach"
        if not photos.clean_words(norm(caption)):  # no caption: the coach was to decide; a guess would put a
            photos.delete(db, ph)                   # meal among the progress photos (it stays in the chat)
            enqueue_text(db, _unsorted(), handler="media")
            return "media_unsorted"
        rule = _caption_rule(caption)
        if rule is None:
            photos.delete(db, ph)
            enqueue_text(db, _unknown_media(), handler="media")
            return "media_unknown"
        kind, pose, note = rule
        photos.update(db, ph, kind=kind, pose=pose or "")
        ph.note = note
        enqueue_text(db, _filed_text(db, kind), handler="photo")
    return "photo"


async def handle_incoming(msg_id: int) -> None:
    media = None
    with session_scope() as db:
        msg = db.get(WaMessage, msg_id)
        if msg is None or msg.status != "received":
            return
        text = msg.body or ""
        n = norm(text)
        handler = None
        if msg.kind == "media":
            media, wa_id = dict(msg.media or {}), msg.wa_id
        elif n in ("ping",):
            enqueue_text(db, f"pong · Fit-OS {get_settings().git_sha[:7]}", handler="ping")
            handler = "ping"
        elif n in HELP_WORDS:
            enqueue_text(db, help_text(), handler="help")
            handler = "help"
        elif n in SICK | TRAVEL | INJURED:
            kind = "sick" if n in SICK else ("travel" if n in TRAVEL else "injured")
            enqueue_text(db, _mark_day(db, kind), handler=kind)
            handler = kind
        elif n in BETTER:
            enqueue_text(db, _better(db), handler="better")
            handler = "better"
        elif items := parse_measurements(n):
            enqueue_text(db, _log_measurements(db, items), handler="measure")
            handler = "measure"
        if handler:
            msg.status, msg.handler = "processed", handler
            return

    if media is not None:
        handler = await handle_media(msg_id, text, media, wa_id)
        with session_scope() as db:
            msg = db.get(WaMessage, msg_id)
            msg.status, msg.handler = "processed", handler
        return

    from .session_flow import handle_text  # noqa: PLC0415 — evita ciclo de imports

    handler = await handle_text(msg_id, text)
    with session_scope() as db:
        msg = db.get(WaMessage, msg_id)
        msg.status, msg.handler = "processed", handler
