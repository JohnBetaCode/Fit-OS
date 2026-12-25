"""Nutrition: daily targets from the person's own data and the intake estimated from their meal photos.

Targets (docs/superpowers/specs/2026-12-10-nutrition-tab-design.md): energy expenditure from the active wearable
(mean `day_kcal` of the 14 days before today, today being partial), else BMR × activity (the scale's BMR, else
Mifflin–St Jeor); kcal by goal; protein by g/kg of body weight; fat by g/kg (0.9, 0.7 when cutting) but ≥ 20% of kcal; carbs the rest.
Intake: the coach's estimate on each meal photo ("Estimado: ~650 kcal · proteína ~32 g · …"), summed per day. A day
is complete with ≥ 3 meals that carry a kcal estimate; only complete days enter the averages.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, timedelta
from statistics import fmean

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.models import ProgressPhoto
from ..i18n import pick
from . import photos, readiness
from . import service as body

GOAL_KCAL_FACTOR = {"fat_loss": 0.80, "recomp": 1.00, "health": 1.00, "strength": 1.05, "hypertrophy": 1.10}
GOAL_PROTEIN_G_PER_KG = {"fat_loss": 2.2, "recomp": 2.0, "hypertrophy": 1.8, "strength": 1.8, "health": 1.4}
# less fat when cutting, so the deficit doesn't come all out of the carbs a lifter trains on
GOAL_FAT_G_PER_KG = {"fat_loss": 0.7, "recomp": 0.9, "health": 0.9, "strength": 0.9, "hypertrophy": 0.9}
FAT_MIN_KCAL_SHARE = 0.20
MEALS_PER_DAY = 4
COMPLETE_MEALS = 3
TDEE_DAYS = 14
TDEE_MIN_DAYS = 5


def _round_to(x: float, step: int) -> int:
    return int(round(x / step) * step)


def compute_targets(weight_kg: float, goal: str, tdee: float) -> dict[str, int]:
    """kcal, protein, carbs, fat and protein per meal for a body weight, a goal and a daily expenditure."""
    goal = goal if goal in GOAL_KCAL_FACTOR else "recomp"
    kcal = tdee * GOAL_KCAL_FACTOR[goal]
    protein = GOAL_PROTEIN_G_PER_KG[goal] * weight_kg
    fat = max(GOAL_FAT_G_PER_KG[goal] * weight_kg, FAT_MIN_KCAL_SHARE * kcal / 9)
    carbs = max(kcal - 4 * protein - 9 * fat, 0) / 4
    return {"kcal": _round_to(kcal, 50), "protein_g": _round_to(protein, 5), "carbs_g": _round_to(carbs, 5),
            "fat_g": _round_to(fat, 5), "protein_per_meal_g": _round_to(protein / MEALS_PER_DAY, 5)}


def mifflin_bmr(weight_kg: float, height_cm: float, age: int, sex: str) -> float:
    return 10 * weight_kg + 6.25 * height_cm - 5 * age + (5 if sex == "male" else -161)


def activity_factor(days_per_week: int) -> float:
    if days_per_week <= 2:
        return 1.375
    return 1.55 if days_per_week <= 4 else 1.725


def estimate_tdee(db: Session, on: date) -> tuple[float, str, int] | None:
    """(kcal per day, source, wearable days used): "wearable", "scale_bmr" or "formula"; None without enough data."""
    src = readiness.source(db)
    if src:
        rows = readiness.rows_between(db, src, on - timedelta(days=TDEE_DAYS), on - timedelta(days=1))
        vals = [r["day_kcal"] for r in rows.values() if r.get("day_kcal")]
        if len(vals) >= TDEE_MIN_DAYS:
            return fmean(vals), "wearable", len(vals)
    prof = body.get_profile(db)
    factor = activity_factor(prof.days_per_week or 4)
    bmr = body.latest_metric(db, "bmr_kcal")
    if bmr is not None:
        return bmr.value * factor, "scale_bmr", 0
    weight = body.latest_metric(db, "weight_kg")
    age = body.age(prof, on)
    if weight is None or not prof.height_cm or age is None:
        return None
    return mifflin_bmr(weight.value, prof.height_cm, age, prof.sex) * factor, "formula", 0


@dataclass
class Targets:
    kcal: int
    protein_g: int
    carbs_g: int
    fat_g: int
    protein_per_meal_g: int
    tdee: int
    tdee_source: str
    tdee_days: int
    weight_kg: float
    weight_on: date
    goal: str


def targets(db: Session, on: date) -> Targets | None:
    """The day's targets, or None without a body weight or any way to estimate the expenditure."""
    weight = body.latest_metric(db, "weight_kg")
    tdee = estimate_tdee(db, on)
    if weight is None or tdee is None:
        return None
    kcal, src, n = tdee
    goal = body.get_profile(db).primary_goal or "recomp"
    return Targets(**compute_targets(weight.value, goal, kcal), tdee=_round_to(kcal, 50), tdee_source=src,
                   tdee_days=n, weight_kg=weight.value, weight_on=weight.measured_on, goal=goal)


@dataclass
class DayIntake:
    day: date
    meals: int
    kcal: int
    protein_g: int
    carbs_g: int
    fat_g: int
    complete: bool


def _cards(db: Session, start: date, end: date) -> dict[date, list[photos.MealCard | None]]:
    out: dict[date, list[photos.MealCard | None]] = {}
    for ph in db.scalars(select(ProgressPhoto).where(ProgressPhoto.kind == "meal", ProgressPhoto.taken_on >= start,
                                                     ProgressPhoto.taken_on <= end)):
        out.setdefault(ph.taken_on, []).append(photos.meal_card(ph.analysis))
    return out


@dataclass
class Dish:
    """The meals that were the same plate, newest first."""
    name: str | None
    meals: list[tuple[ProgressPhoto, photos.MealCard | None]]

    @property
    def days(self) -> list[date]:
        return list(dict.fromkeys(ph.taken_on for ph, _card in self.meals))

    @property
    def slots(self) -> set[str]:
        """The meals of the day it was eaten at (the same plate can be a breakfast and a dinner)."""
        found = (meal_slot(card.label if card and card.label else ph.note) for ph, card in self.meals)
        return {s for s in found if s}


def _plain(text: str) -> str:
    """Lower case words without accents or punctuation."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))
    return " ".join(re.findall(r"\w+", plain))


# meal of the day → its words in a meal's name; after training wins ("snack post-entreno", "comida post-entreno")
MEAL_SLOTS = {
    "post_workout": re.compile(r"\bpost ?(entren|work|gym)"),
    "breakfast": re.compile(r"\b(desayuno|breakfast)\b"),
    "lunch": re.compile(r"\b(almuerzo|lunch)\b"),
    "dinner": re.compile(r"\b(comida|cena|dinner|supper)\b"),
}


def meal_slot(label: str | None) -> str | None:
    """"snack post-entreno" → "post_workout"; None when the name doesn't say which meal it was."""
    text = _plain(label or "")
    return next((slot for slot, rx in MEAL_SLOTS.items() if rx.search(text)), None)


def slot_labels(dishes: list[Dish]) -> dict[str, str]:
    """The filter of the meal gallery, in the order of the day: only meals there are photos of."""
    names = {"breakfast": pick("Desayuno", "Breakfast"), "lunch": pick("Almuerzo", "Lunch"),
             "dinner": pick("Comida", "Dinner"), "post_workout": pick("Post-entreno", "Post-workout")}
    have = {s for d in dishes for s in d.slots}
    return {k: v for k, v in names.items() if k in have}


def dishes(db: Session) -> list[Dish]:
    """Every meal photo grouped by dish, the last eaten first. Same dish = same "Plato:" text but for case, accents
    and punctuation: another amount is another dish, and a photo without that line stays on its own."""
    out: dict[str | int, Dish] = {}
    for ph in db.scalars(select(ProgressPhoto).where(ProgressPhoto.kind == "meal")
                         .order_by(ProgressPhoto.taken_on.desc(), ProgressPhoto.id)):
        card = photos.meal_card(ph.analysis)
        name = card.dish if card else None
        key = (_plain(name) if name else "") or ph.id
        out.setdefault(key, Dish(name, [])).meals.append((ph, card))
    return list(out.values())


def _intake(day: date, cards: list[photos.MealCard | None]) -> DayIntake:
    def total(attr: str) -> int:
        return sum(getattr(c, attr) or 0 for c in cards if c)

    with_kcal = sum(1 for c in cards if c and c.kcal)
    return DayIntake(day, meals=len(cards), kcal=total("kcal"), protein_g=total("protein_g"),
                     carbs_g=total("carbs_g"), fat_g=total("fat_g"), complete=with_kcal >= COMPLETE_MEALS)


def days(db: Session, start: date, end: date) -> list[DayIntake]:
    """Every day in [start, end], newest first, with the sum of its meals (zeros on a day without meals)."""
    cards = _cards(db, start, end)
    n = (end - start).days
    return [_intake(d, cards.get(d, [])) for d in (end - timedelta(days=i) for i in range(n + 1))]


def week(db: Session, on: date) -> dict:
    """The 7 days ending `on`, how many are complete, their average, and the average protein per meal."""
    start = on - timedelta(days=6)
    rows = days(db, start, on)
    full = [r for r in rows if r.complete]
    avg = None
    if full:
        def mean(attr: str) -> int:
            return round(fmean(getattr(r, attr) for r in full))

        avg = DayIntake(on, meals=mean("meals"), kcal=mean("kcal"), protein_g=mean("protein_g"),
                        carbs_g=mean("carbs_g"), fat_g=mean("fat_g"), complete=True)
    proteins = [c.protein_g for cs in _cards(db, start, on).values() for c in cs if c and c.protein_g]
    return {"days": rows, "complete": len(full), "avg": avg,
            "protein_per_meal": fmean(proteins) if proteins else None}
