"""Changes the coach proposes in WhatsApp or the web chat wait here until the person says yes or no.

One proposal per person (pref `coach_pending`): every change tool call of one coach turn, confirmed or dropped
together. It is answered in the channel it was made in and lives `TTL`; a yes/no that arrives up to `GRACE`
after it expired gets "that expired" instead of falling through to the commands ("sí" starts today's plan).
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
YES = {"si", "ok", "okay", "yes", "yep", "sure", "dale", "hazlo", "confirmo", "va", "vale", "claro", "perfecto"}
NO = {"no", "nop", "nope", "cancela", "cancelar", "cancel"}
TAIL = {"porfa", "por", "favor", "gracias", "dale", "hazlo", "perfecto", "claro", "mejor", "ya", "ok", "vale",
        "si", "no", "please", "thanks", "do", "it", "go", "ahead", "nop", "va"}
YES_EMOJI, NO_EMOJI = ("👍", "✅", "👌", "🙌", "💪"), ("👎", "❌", "🚫")


def classify(text: str) -> str | None:
    """"yes", "no" or None for a short reply: "Sí.", "si porfa", "👍", "no, gracias"; never "no tengo barra"."""
    from ..wa.router import norm

    raw = (text or "").strip()
    if raw and all(ch in "".join(YES_EMOJI) + " \ufe0f" for ch in raw):
        return "yes"
    if raw and all(ch in "".join(NO_EMOJI) + " \ufe0f" for ch in raw):
        return "no"
    words = re.sub(r"[^a-z0-9 ]", " ", norm(raw)).split()
    if not words or len(words) > 4:
        return None
    if words[0] == "mejor" and words[1:2] == ["no"]:
        words = words[1:]
    head, tail = words[0], words[1:]
    if not all(w in TAIL for w in tail):
        return None
    if head in YES:
        return "yes"
    if head in NO:
        return "no"
    return None


def _age(p: dict) -> timedelta:
    try:
        return utcnow() - datetime.fromisoformat(p["created_at"])
    except (KeyError, ValueError):
        return GRACE + TTL + timedelta(seconds=1)


def add(db: Session, channel: str, thread_id: int | None, turn_id: str, name: str, args: dict,
        summary: str) -> None:
    """Add one proposed call; calls of the same turn add up, a new turn starts a new proposal."""
    cur = prefs.get(db, PREF) or {}
    if cur.get("turn_id") != turn_id:
        cur = {"turn_id": turn_id, "channel": channel, "thread_id": thread_id,
               "created_at": utcnow().isoformat(), "calls": []}
    cur["calls"] = [*cur.get("calls", []), {"name": name, "args": args, "summary": summary}]
    prefs.set_(db, PREF, cur)


def get(db: Session, channel: str) -> dict | None:
    """The fresh proposal made in `channel`, if any."""
    p = prefs.get(db, PREF)
    if not p or not p.get("calls") or p.get("channel") != channel or _age(p) > TTL:
        return None
    return p


def turn_calls(db: Session, turn_id: str) -> list[dict]:
    """The calls already proposed in this coach turn (to dry-run a new one on top of them)."""
    p = prefs.get(db, PREF) or {}
    return list(p.get("calls") or []) if p.get("turn_id") == turn_id else []


def expired_recently(db: Session, channel: str) -> bool:
    p = prefs.get(db, PREF)
    return bool(p) and bool(p.get("calls")) and p.get("channel") == channel and TTL < _age(p) <= TTL + GRACE


def _answered(db: Session, channel: str) -> None:
    """Forget the proposal but remember it was just answered (so an "ok" right after is only an acknowledgement)."""
    prefs.set_(db, PREF, {"channel": channel, "answered_at": utcnow().isoformat()})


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


def moved_on(channel: str) -> None:
    """Another message arrived instead of a yes/no: the person moved on, so the proposal is dropped (a "sí" said
    later for something else must not apply it)."""
    from ..core.db import session_scope

    with session_scope() as db:
        cancel(db, channel)


def confirm(db: Session, channel: str) -> list[str]:
    """Run every call of the proposal in `db`'s transaction (the caller commits, or rolls back on ToolError)."""
    from . import tools

    p = get(db, channel)
    if p is None:
        return []
    for call in p["calls"]:
        tools.run(db, call["name"], call["args"], actor="llm")
    _answered(db, channel)
    return [call["summary"] for call in p["calls"]]  # what the person said yes to


def answer(channel: str, text: str, decision: str | None = None) -> tuple[str, str | None] | None:
    """If `text` answers a proposal in `channel`: apply or drop it and return (outcome, reply text or None).
    Outcomes: coach_confirm, coach_confirm_failed, coach_cancel, coach_expired, coach_ack (an "ok" right after an
    answer: no reply). Anything that isn't a yes/no, or with nothing to answer: None."""
    from ..core.db import session_scope

    said = decision or classify(text)  # a button passes its decision; typed text is classified
    if said is None:
        return None
    with session_scope() as db:
        if get(db, channel) is None:
            if expired_recently(db, channel):
                _answered(db, channel)
                return "coach_expired", _("Esa propuesta expiró: pídemela otra vez.")
            if just_answered(db, channel):
                return "coach_ack", None
            return None
        if said == "no":
            _answered(db, channel)
            return "coach_cancel", _("Listo, no cambio nada.")
    try:
        with session_scope() as db:
            done = confirm(db, channel)
    except Exception as e:  # noqa: BLE001 - a ToolError, or anything unexpected: nothing was kept either way
        from .tools import ToolError

        if not isinstance(e, ToolError):
            log.exception("confirming a coach proposal failed")
        with session_scope() as db:
            _answered(db, channel)
        return "coach_confirm_failed", _("No pude aplicarlo ({error}); no cambié nada.",
                                         error=e if isinstance(e, ToolError) else type(e).__name__)
    return "coach_confirm", "\n".join(_("Hecho ✅: {summary}", summary=s) for s in done)
