"""Evening summary: the day's workout, food against the targets and recovery, in one WhatsApp message with a
picture of the recovery body map. Numbers come from the existing services; the coach LLM only comments, and
rule-based notes stand in when it isn't available."""

from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..body import days, nutrition
from ..body.service import get_profile
from ..catalog.service import muscle_label
from ..core.models import WorkoutSession
from ..i18n import _
from . import assist, metrics, recovery

MIN_MEALS = 3  # a day with fewer meal photos isn't complete (same rule as the Nutrition tab)


def evening_report(db: Session, on: date) -> dict:
    """Everything the evening message says about `on`, as data."""
    from ..wa.session_flow import _summary_text  # noqa: PLC0415 - the close-of-session text, reused as is

    sessions = list(db.scalars(select(WorkoutSession).where(WorkoutSession.date == on)
                               .order_by(WorkoutSession.started_at, WorkoutSession.id)))
    done = [ws for ws in sessions if ws.state == "completed"]
    sleep = energy = None
    if done:
        sleep, energy, _text = assist.parse_note(done[-1].notes)
    mark = days.between(db, on, on).get(on)
    rows = sorted(recovery.recovery(db), key=lambda r: -r.fatigue)
    groups: dict[str, list[str]] = {"fatigued": [], "recovering": [], "ready": []}
    for r in rows:
        groups[r.status].append(muscle_label(r.key))
    return {
        "date": on,
        "workouts": [_summary_text(db, ws) for ws in done],
        "active": any(ws.state != "completed" for ws in sessions),
        "marked": days.label(mark.kind) if mark else None,
        "intake": nutrition.days(db, on, on)[0],
        "targets": nutrition.targets(db, on),
        "recovery": groups,
        "session_min": sum(metrics.session_summary(db, ws.id)["duration_min"] for ws in done),
        "planned_min": get_profile(db).session_minutes if done else None,
        "sleep": sleep,
        "energy": energy,
    }


def rule_notes(r: dict) -> list[str]:
    """Up to three plain notes from the numbers, for when the coach LLM can't comment."""
    notes: list[str] = []
    intake, t = r["intake"], r["targets"]
    if intake.meals < MIN_MEALS:
        notes.append(_("Faltan fotos de comida ({n} de 3): sin ellas el balance se queda corto.", n=intake.meals))
    elif t is not None:
        if intake.protein_g < 0.8 * t.protein_g:
            notes.append(_("Proteína baja: {p} de {t} g. Suma una porción en la próxima comida.",
                           p=intake.protein_g, t=t.protein_g))
        if abs(intake.kcal - t.kcal) > 0.15 * t.kcal:
            notes.append(_("Calorías lejos de la meta: {k} de {t} kcal.", k=intake.kcal, t=t.kcal))
    planned = r.get("planned_min")
    if r.get("workouts") and planned and r.get("session_min", 0) > 1.5 * planned:
        notes.append(_("Entreno de {m} min para un plan de {p}: recorta series o descansos.",
                       m=r["session_min"], p=planned))
    sleep, energy = r.get("sleep"), r.get("energy")
    if any(x is not None and x <= 2 for x in (sleep, energy)):
        notes.append(_("Hoy dormiste o rendiste poco (sueño {s}/5 · energía {e}/5): prioriza dormir temprano.",
                       s=sleep or "?", e=energy or "?"))
    return notes[:3]


def _food_line(intake: nutrition.DayIntake, t: nutrition.Targets | None) -> str:
    if intake.meals == 0:
        return _("🍽️ Sin fotos de comida hoy")
    meals = _("1 comida") if intake.meals == 1 else _("{n} comidas", n=intake.meals)
    if t is None:
        return _("🍽️ {kcal} kcal · P {p} · C {c} · G {f} g · {meals}", kcal=intake.kcal, p=intake.protein_g,
                 c=intake.carbs_g, f=intake.fat_g, meals=meals)
    return _("🍽️ {kcal} / {tk} kcal · P {p}/{tp} · C {c}/{tc} · G {f}/{tf} g · {meals}", kcal=intake.kcal,
             tk=t.kcal, p=intake.protein_g, tp=t.protein_g, c=intake.carbs_g, tc=t.carbs_g, f=intake.fat_g,
             tf=t.fat_g, meals=meals)


def report_text(r: dict, comment: list[str]) -> str:
    """The message: header, workout, food, recovery and the comment lines."""
    lines = [_("🌙 *Balance del día* · {d}", d=r["date"].strftime("%d/%m"))]
    lines.extend(r["workouts"])
    if r["active"]:
        lines.append(_("⏳ Entreno en curso: ciérralo para que cuente."))
    if not r["workouts"] and not r["active"]:
        lines.append(_("📌 Día marcado: {label}", label=r["marked"]) if r["marked"] else _("😴 Día de descanso"))
    lines.append(_food_line(r["intake"], r["targets"]))
    for status, fmt in (("fatigued", _("🔴 Fatigado: {names}")), ("recovering", _("🟠 Recuperando: {names}")),
                        ("ready", _("🟢 Listo: {names}"))):
        if r["recovery"].get(status):
            lines.append(fmt.replace("{names}", ", ".join(r["recovery"][status])))
    lines.extend(f"💬 {c}" for c in comment)
    return "\n".join(lines)
