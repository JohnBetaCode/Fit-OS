"""What a real gym session in the WhatsApp group showed the coach getting wrong (2026-12-21): loose exercise
names, cardio as reps, logging what was done, text the set parser can't read, and confirmations."""

from __future__ import annotations

import pytest
from factories import make_exercise
from test_coach_tools import _live
from test_days import world  # noqa: F401 (fixture)

from fitos.catalog.service import search_loose
from fitos.coach import tools
from fitos.core.models import PlannedItem
from fitos.training import assist
from fitos.wa import cards

# ── search ──────────────────────────────────────────────────────────────────

def test_loose_search_finds_mixed_words(world, db):  # noqa: F811
    make_exercise(db, "cable_curl", name="Cable Curl", muscle="biceps", tag="cable").name_es = "Curl de bíceps en polea"
    make_exercise(db, "one_arm_pd", name="Cable One Arm Tricep Pushdown", muscle="triceps", tag="cable")
    db.flush()
    assert search_loose(db, "curl bajo polea")[0].id == "cable_curl"
    assert search_loose(db, "single arm triceps pushdown")[0].id == "one_arm_pd"
    assert search_loose(db, "Curl de bíceps en polea")[0].id == "cable_curl"  # the exact search still first


def test_loose_search_ignores_empty_queries(world, db):  # noqa: F811
    assert search_loose(db, "de la en") == [] and search_loose(db, " ¿? ") == []
    assert search_loose(db, "", muscle="biceps")  # no words at all: browsing by muscle still works


def test_coach_search_returns_both_names(world, db):  # noqa: F811
    out = tools.run(db, "search_exercises", {"query": "curl bajo polea"})
    assert out and {"name_es", "name_en"} <= set(out[0])


# ── cardio is timed ─────────────────────────────────────────────────────────

def _elliptical(db):
    ex = make_exercise(db, "elliptical", name="Walk Elliptical Cross Trainer", muscle="quads", pattern="cardio",
                       tag="machine", load_kind="duration")
    ex.name_es = "Elíptica"
    db.flush()
    return ex


def test_cardio_added_mid_workout_is_timed(world, db):  # noqa: F811
    _elliptical(db)
    plan, ws = _live(db)
    item = assist.add(db, plan, exercise_id="elliptical")
    assert (item.sets, item.slot["duration_min"]) == (1, [20, 25]) and cards.is_timed(item)


def test_add_exercise_takes_minutes_for_cardio(world, db):  # noqa: F811
    _elliptical(db)
    plan, ws = _live(db)
    out = tools.run(db, "add_exercise", {"exercise_id": "elliptical", "weight_kg": 0, "minutes": 15})
    item = db.get(PlannedItem, out["planned_item_id"])
    assert item.slot["duration_min"] == [15, 15] and "15 min" in out["summary"]


def test_minutes_on_a_lift_are_refused(world, db):  # noqa: F811
    _live(db)
    with pytest.raises(tools.ToolError):
        tools.run(db, "add_exercise", {"exercise_id": "crunch", "weight_kg": 0, "minutes": 15})
