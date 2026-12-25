"""Injuries don't stay marked forever. After a few days Fit-OS asks how it is (Today and the morning message); a mild
one that nobody confirms unmarks itself at the end of the day. A moderate or strong one only asks: training a joint
that still hurts is the person's call. "Still hurts" starts the count again."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy.orm import Session

from ..core.models import AuditLog, Profile
from ..core.timeutil import fmt_date
from ..i18n import _
from . import service as body

ASK_AFTER = {"leve": 2, "moderada": 7, "fuerte": 14}  # days
UNMARK_AFTER = {"leve": 5}


@dataclass
class Due:
    area: str
    label: str
    days: int  # since it was marked
    unmarks_on: date | None  # None: only the person can unmark it


def _counts_from(injury: dict) -> date | None:
    """The last day the person said it hurt (None on records from before dates were kept)."""
    on = injury.get("checked") or injury.get("since")
    return date.fromisoformat(on) if on else None


def _unmarks_on(injury: dict) -> date | None:
    start, n = _counts_from(injury), UNMARK_AFTER.get(injury.get("severity") or "leve")
    return start + timedelta(days=n) if start and n else None


def due(prof: Profile, today: date) -> list[Due]:
    """The active injuries it's time to ask about."""
    out = []
    for i in body.active_injuries(prof):
        start = _counts_from(i)
        if start and (today - start).days >= ASK_AFTER.get(i.get("severity") or "leve", ASK_AFTER["fuerte"]):
            since = date.fromisoformat(i.get("since") or start.isoformat())
            off = _unmarks_on(i)
            out.append(Due(i["area"], body.label("joint", i["area"]), (today - since).days, off and max(off, today)))
    return out


def _resolve(db: Session, prof: Profile, areas: set[str], actor: str) -> None:
    for i in body.active_injuries(prof):
        if i.get("area") in areas:
            db.add(AuditLog(actor=actor, tool="resolve_injury", entity="profile", entity_id=i["area"], before=i))
    prof.injuries = [{**i, "active": False} if i.get("area") in areas else i for i in prof.injuries or []]


def answer(db: Session, areas: set[str], still: bool, today: date) -> None:
    prof = body.get_profile(db)
    if still:
        prof.injuries = [{**i, "checked": today.isoformat()} if i.get("area") in areas and i.get("active", True) else i
                         for i in prof.injuries or []]
    else:
        _resolve(db, prof, areas, "user")


def expire(db: Session, today: date) -> list[str]:
    """End of the day: unmark the mild ones nobody confirmed; the areas unmarked."""
    prof = body.get_profile(db)
    prof.injuries = [{**i, "since": today.isoformat()} if i.get("active", True) and not _counts_from(i) else i
                     for i in prof.injuries or []]
    areas = {i["area"] for i in body.active_injuries(prof) if (on := _unmarks_on(i)) and on <= today}
    if areas:
        _resolve(db, prof, areas, "system")
    return sorted(areas)


def morning_line(db: Session, today: date) -> str | None:
    asked = due(body.get_profile(db), today)
    if not asked:
        return None
    text = "🩹 " + _("¿Cómo sigue tu molestia ({areas})? Si ya pasó, responde *ya estoy bien*.",
                     areas=", ".join(d.label for d in asked))
    dates = [d.unmarks_on for d in asked if d.unmarks_on]
    if dates:
        text += " " + _("La leve se desmarca sola el {date} si no dices nada; si sigue, dilo en Hoy.",
                        date=fmt_date(min(dates)))
    return text
