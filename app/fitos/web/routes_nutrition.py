"""Nutrition tab: daily targets from your own data, today's intake and the last 7 days from your meal photos, and the
meals themselves (docs/superpowers/specs/2026-12-10-nutrition-tab-design.md)."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from ..body import nutrition, photos
from ..body import service as body
from ..core.db import get_db
from ..core.timeutil import local_today
from .ui import render

router = APIRouter()


def day_scores(dishes: list[nutrition.Dish]) -> dict[date, float | None]:
    """The average score of each day with meals."""
    cards: dict[date, list] = {}
    for ph, card in (m for d in dishes for m in d.meals):
        cards.setdefault(ph.taken_on, []).append(card)
    return {day: photos.day_score(cs) for day, cs in cards.items()}


@router.get("/nutricion", response_class=HTMLResponse)
def nutrition_page(request: Request, db: Session = Depends(get_db)):
    body.ensure_defaults(db)
    today = local_today()
    dishes = nutrition.dishes(db)
    goal = body.get_profile(db).primary_goal
    per_kg = nutrition.GOAL_PROTEIN_G_PER_KG.get(goal, nutrition.GOAL_PROTEIN_G_PER_KG["recomp"])
    fat_kg = nutrition.GOAL_FAT_G_PER_KG.get(goal, nutrition.GOAL_FAT_G_PER_KG["recomp"])
    return render(request, "nutrition.html", "nutricion", targets=nutrition.targets(db, today),
                  intake=nutrition.days(db, today, today)[0], week=nutrition.week(db, today),
                  dishes=dishes, slots=nutrition.slot_labels(dishes), day_scores=day_scores(dishes), today=today, complete_meals=nutrition.COMPLETE_MEALS,
                  goal_label=body.label("goal", goal), protein_per_kg=f"{per_kg:g}",
                  fat_per_kg=f"{fat_kg:g}")
