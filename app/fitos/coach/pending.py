"""Changes the coach proposes in WhatsApp or the web chat wait here until the person says yes or no.

One proposal per person (pref `coach_pending`): every change tool call of one coach turn, confirmed or dropped
together. It is answered in the channel it was made in and lives `TTL`; a yes/no that arrives up to `GRACE`
after it expired gets "that expired" instead of falling through to the commands ("sí" starts today's plan).
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from ..core import prefs
from ..core.timeutil import utcnow
from ..i18n import _

PREF = "coach_pending"
TTL = timedelta(minutes=30)
GRACE = timedelta(hours=2)
YES = {"si", "ok", "yes", "yep", "sure", "dale", "hazlo", "confirmo"}  # already normalized (no accents)
NO = {"no", "nop", "cancela", "cancelar", "cancel", "mejor no"}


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
    if not p or p.get("channel") != channel or _age(p) > TTL:
        return None
    return p


def expired_recently(db: Session, channel: str) -> bool:
    p = prefs.get(db, PREF)
    return bool(p) and p.get("channel") == channel and TTL < _age(p) <= TTL + GRACE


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
    prefs.set_(db, PREF, None)
    return [call["summary"] for call in p["calls"]]  # what the person said yes to


def answer(channel: str, normalized: str) -> tuple[str, str] | None:
    """If `normalized` answers a proposal in `channel`: apply or drop it and return (outcome, reply text).
    Outcomes: coach_confirm, coach_confirm_failed, coach_cancel, coach_expired. Otherwise None."""
    from ..core.db import session_scope
    from .tools import ToolError

    is_yes, is_no = normalized in YES, normalized in NO
    if not (is_yes or is_no):
        return None
    with session_scope() as db:
        if get(db, channel) is None:
            if expired_recently(db, channel):
                cancel(db, channel)
                return "coach_expired", _("Esa propuesta expiró: pídemela otra vez.")
            return None
        if is_no:
            cancel(db, channel)
            return "coach_cancel", _("Listo, no cambio nada.")
    try:
        with session_scope() as db:
            done = confirm(db, channel)
    except ToolError as e:
        with session_scope() as db:
            cancel(db, channel)
        return "coach_confirm_failed", _("No pude aplicarlo ({error}); no cambié nada.", error=e)
    return "coach_confirm", "\n".join(_("Hecho ✅: {summary}", summary=s) for s in done)
