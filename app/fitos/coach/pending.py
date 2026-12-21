"""Changes the coach proposes in WhatsApp or the web chat wait here until the person says yes or no.

One proposal per person (pref `coach_pending`): the change tool calls of the coach's turns in one channel add
up (each new one refreshes `TTL`) and are confirmed or dropped together. Every coach reply that leaves them
pending ends with a line the code writes (`pending_line`), and that line "arms" them: a typed yes/no only answers
a proposal whose list was the last thing the app said; another reply in between (a command, a filed picture)
disarms it without dropping it, and the next coach reply lists it again. A yes/no that arrives up to `GRACE`
after it expired gets "that expired" instead of falling through to the commands ("sí" starts today's plan).
What the last answer did is kept (`last`) and told once to the coach in its context card (`take_outcome`).
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from ..core import prefs
from ..core.timeutil import utcnow
from ..i18n import _

log = logging.getLogger(__name__)

PREF = "coach_pending"
TTL = timedelta(minutes=30)
GRACE = timedelta(hours=2)
ACK = timedelta(minutes=10)  # a yes/no this soon after answering is an acknowledgement ("ok"), not a command
def _squash(word: str) -> str:
    """Stretched letters count once: "siiii" → "si", "daleee" → "dale", "nooo" → "no"."""
    return re.sub(r"(.)\1+", r"\1", word)


YES = {_squash(w) for w in (
    "si", "ok", "okay", "yes", "yep", "yeah", "sure", "dale", "hazlo", "confirmo", "confirmado", "va", "vale",
    "claro", "perfecto", "sip", "sisas", "listo", "obvio", "hagale", "venga", "correcto", "exacto")}
NO = {_squash(w) for w in ("no", "nop", "nope", "cancela", "cancelar", "cancel")}
TAIL = {_squash(w) for w in (
    "porfa", "por", "favor", "gracias", "dale", "hazlo", "perfecto", "claro", "mejor", "ya", "ok", "vale", "si",
    "no", "please", "thanks", "do", "it", "go", "ahead", "nop", "va", "hp", "parce", "bro", "man", "pues", "todo",
    "todos", "eso", "listo")}
PARTIAL = {"todo", "todos"}  # "no todos" = only some of them: the coach asks which
YES_EMOJI, NO_EMOJI = ("👍", "✅", "👌", "🙌", "💪"), ("👎", "❌", "🚫")


def classify(text: str) -> str | None:
    """"yes", "no" or None for a short reply: "Sí.", "si porfa", "Siiii hp", "de una", "👍", "no, gracias";
    never "no tengo barra", "sí, el primero", "si una", "no todos" or "si no" (those go to the coach)."""
    raw = (text or "").strip()
    if raw and all(ch in "".join(YES_EMOJI) + " \ufe0f" for ch in raw):
        return "yes"
    if raw and all(ch in "".join(NO_EMOJI) + " \ufe0f" for ch in raw):
        return "no"
    words = _words(raw)
    if not words or len(words) > 4:
        return None
    if words[0] == "mejor" and words[1:2] == ["no"]:
        words = words[1:]
    head, tail = words[0], words[1:]
    if not all(w in TAIL for w in tail):
        return None
    if head in YES and not any(w in NO for w in tail):
        return "yes"
    if head in NO and "si" not in tail and not _partial(words):
        return "no"
    return None


def _partial(words: list[str]) -> bool:
    """"no todos" / "no todo, porfa": only some of them (the coach asks which); not "no, todo bien así"."""
    return len(words) > 1 and words[1] in PARTIAL and all(w in TAIL for w in words[2:])


def _words(text: str) -> list[str]:
    """Normalized words, stretched letters squashed, "de una" read as "si"."""
    from ..wa.router import norm

    words = [_squash(w) for w in re.sub(r"[^a-z0-9 ]", " ", norm(text)).split()]
    out: list[str] = []
    for w in words:
        if w == "una" and out[-1:] == ["de"]:
            out[-1] = "si"
        else:
            out.append(w)
    return out


def _age(p: dict) -> timedelta:
    try:
        return utcnow() - datetime.fromisoformat(p["created_at"])
    except (KeyError, ValueError):
        return GRACE + TTL + timedelta(seconds=1)


def add(db: Session, channel: str, thread_id: int | None, turn_id: str, name: str, args: dict,
        summary: str) -> None:
    """Add one proposed call to the fresh proposal of `channel` (whatever the turn), refreshing its TTL; a stale
    one, another channel's or another web conversation's is replaced. The same call proposed again in a later turn
    is kept once (twice in one turn is meant: "move it up two places"). A new call isn't armed until a reply
    lists it."""
    cur = prefs.get(db, PREF) or {}
    fresh = get(db, channel)
    if fresh is None or (channel == "web" and fresh.get("thread_id") not in (None, thread_id)):
        last = cur.get("last") if cur.get("channel") == channel else None
        cur = {"channel": channel, "thread_id": thread_id, "calls": [], "last": last}
    call = {"name": name, "args": args, "summary": summary, "turn": turn_id}
    calls = list(cur.get("calls") or [])
    if not any(c["name"] == name and c["args"] == args and c.get("turn") != turn_id for c in calls):
        calls.append(call)
    prefs.set_(db, PREF, {**cur, "turn_id": turn_id, "created_at": utcnow().isoformat(), "calls": calls,
                          "armed": False})


def get(db: Session, channel: str) -> dict | None:
    """The fresh proposal made in `channel`, if any."""
    p = prefs.get(db, PREF)
    if not p or not p.get("calls") or p.get("channel") != channel or _age(p) > TTL:
        return None
    return p


def mine(db: Session, channel: str, thread_id: int | None = None) -> dict | None:
    """The fresh proposal of `channel`; in the web, only if it belongs to this conversation (or none is given):
    another conversation's isn't shown there, so nothing typed there may answer it."""
    p = get(db, channel)
    if p is None or (channel == "web" and thread_id is not None and p.get("thread_id") not in (None, thread_id)):
        return None
    return p


def calls(db: Session, channel: str, thread_id: int | None = None) -> list[dict]:
    """Every call pending in `channel` (a new one is dry-run on top of them); in the web, only this
    conversation's (another one's is replaced by `add`)."""
    p = mine(db, channel, thread_id)
    return list(p["calls"]) if p else []


def drop(db: Session, channel: str, gone: list[dict]) -> None:
    """Take calls that can no longer apply off the list (the rest keep waiting)."""
    p = get(db, channel)
    if p is not None:
        left = list(p["calls"])
        for c in gone:  # one entry per gone call: two equal ones from one turn are two changes
            if c in left:
                left.remove(c)
        prefs.set_(db, PREF, {**p, "calls": left})


def pending_line(db: Session, channel: str, thread_id: int | None = None) -> str:
    """The line that ends a coach reply while changes wait: written by the code, so the list the person says yes
    to is always the true one ("" when nothing waits)."""
    p = mine(db, channel, thread_id)
    if p is None:
        return ""
    return _("⏳ Pendiente: {items}. ¿Lo hago? (sí/no)", items="; ".join(c["summary"] for c in p["calls"]))


def arm(db: Session, channel: str, thread_id: int | None = None) -> None:
    """The pending list was just shown to the person: a yes/no now answers it, and its 30 minutes start again."""
    p = mine(db, channel, thread_id)
    if p is not None:
        line = pending_line(db, channel, thread_id)
        prefs.set_(db, PREF, {**p, "armed": True, "line": line, "created_at": utcnow().isoformat()})


QUIET = {"rest", "card", "set", "next", "media", "video", "warmup"}  # tell, never ask: a yes isn't for them


def sent(db: Session, body: str, handler: str | None = None) -> None:
    """Any WhatsApp message queued after the list (a command's answer, the scheduler's) disarms it, unless it is
    the reply that carries the list or one that asks nothing (the rest timer, a card)."""
    if handler in QUIET:
        return
    p = get(db, "wa")
    if p is not None and p.get("armed") and (not p.get("line") or p["line"] not in (body or "")):
        prefs.set_(db, PREF, {**p, "armed": False})


def disarm(channel: str) -> None:
    """Another reply went out after the list (a command, a filed picture): keep the changes, but a yes now
    answers that reply, not them; the next coach reply lists them again."""
    from ..core.db import session_scope

    with session_scope() as db:
        p = get(db, channel)
        if p is not None and p.get("armed"):
            prefs.set_(db, PREF, {**p, "armed": False})


def _remember(db: Session, channel: str, said: str, p: dict | None, error: str | None = None) -> None:
    """Forget the proposal but keep what the answer did, for the coach's card and for "ok" right after it."""
    items = [c["summary"] for c in (p or {}).get("calls") or []]
    prefs.set_(db, PREF, {"channel": channel, "answered_at": utcnow().isoformat(),
                          "last": {"said": said, "items": items, "error": error}})


def take_outcome(db: Session, channel: str) -> str | None:
    """What the last answer in `channel` did, told once to the coach (then forgotten)."""
    p = prefs.get(db, PREF) or {}
    last = p.get("last")
    if not last or p.get("channel") != channel:
        return None
    prefs.set_(db, PREF, {**p, "last": None})
    items = "; ".join(last.get("items") or []) or "—"
    said = last.get("said")
    if said == "yes":
        return _("La última respuesta del usuario (sí) aplicó: {items}.", items=items)
    if said == "no":
        return _("La última respuesta del usuario (no) descartó: {items}.", items=items)
    if said == "expired":
        return _("La propuesta expiró sin aplicarse: {items}.", items=items)
    return _("El «sí» del usuario falló ({error}); no se aplicó nada de: {items}.", error=last.get("error") or "?",
             items=items)


def expired_recently(db: Session, channel: str) -> bool:
    p = prefs.get(db, PREF)
    return bool(p) and bool(p.get("calls")) and p.get("channel") == channel and TTL < _age(p) <= TTL + GRACE


def just_answered(db: Session, channel: str) -> bool:
    p = prefs.get(db, PREF) or {}
    if p.get("calls") or p.get("channel") != channel or not p.get("answered_at"):
        return False
    try:
        return utcnow() - datetime.fromisoformat(p["answered_at"]) <= ACK
    except ValueError:
        return False


def cancel(db: Session, channel: str) -> bool:
    p = prefs.get(db, PREF)
    if not p or p.get("channel") != channel:
        return False
    prefs.set_(db, PREF, None)
    return True


def confirm(db: Session, channel: str) -> list[str]:
    """Run every call of the proposal in `db`'s transaction (the caller commits, or rolls back on ToolError)."""
    from . import tools

    p = get(db, channel)
    if p is None:
        return []
    for call in p["calls"]:
        tools.run(db, call["name"], call["args"], actor="llm")
    _remember(db, channel, "yes", p)
    return [call["summary"] for call in p["calls"]]  # what the person said yes to


def rejects(text: str) -> bool:
    """A "no" followed by what to do instead ("no, el de máquina", "mejor no, otro día")."""
    words = _words(text or "")
    if words[:1] == ["mejor"]:
        words = words[1:]
    return len(words) > 1 and words[0] in NO and not _partial(words)


def answer(channel: str, text: str, decision: str | None = None,
           thread_id: int | None = None) -> tuple[str, str | None] | None:
    """If `text` answers a proposal in `channel`: apply or drop it and return (outcome, reply text or None).
    Outcomes: coach_confirm, coach_confirm_failed, coach_cancel, coach_expired, coach_ack (an "ok" right after an
    answer: no reply). Anything that isn't a yes/no, or with nothing to answer: None. A "no" with a correction
    drops the listed changes and still returns None, so the coach reads the correction."""
    from ..core.db import session_scope

    said = decision or classify(text)  # a button passes its decision; typed text is classified
    if said is None:
        if rejects(text):
            with session_scope() as db:
                p = mine(db, channel, thread_id)
                if p is not None and p.get("armed", True):
                    _remember(db, channel, "no", p)
        return None
    with session_scope() as db:
        p = mine(db, channel, thread_id)
        if p is None and channel == "web" and get(db, channel) is not None:
            return None  # another conversation's proposal: not shown here
        if p is None:
            if expired_recently(db, channel):
                _remember(db, channel, "expired", prefs.get(db, PREF))
                return "coach_expired", _("Esa propuesta expiró: pídemela otra vez.")
            if just_answered(db, channel):
                return "coach_ack", None
            return None
        if decision is None and not p.get("armed", True):  # (a proposal stored before arming existed counts)
            return None  # typed after another reply: it answers that reply, not this list
        if said == "no":
            _remember(db, channel, "no", p)
            return "coach_cancel", _("Listo, no cambio nada.")
    try:
        with session_scope() as db:
            done = confirm(db, channel)
    except Exception as e:  # noqa: BLE001 - a ToolError, or anything unexpected: nothing was kept either way
        from .tools import ToolError

        if not isinstance(e, ToolError):
            log.exception("confirming a coach proposal failed")
        error = str(e) if isinstance(e, ToolError) else type(e).__name__
        with session_scope() as db:
            _remember(db, channel, "failed", p, error)
        return "coach_confirm_failed", _("No pude aplicarlo ({error}); no cambié nada.", error=error)
    return "coach_confirm", "\n".join(_("Hecho ✅: {summary}", summary=s) for s in done)
