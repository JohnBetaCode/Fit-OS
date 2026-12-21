"""What a real gym session in the WhatsApp group showed the coach getting wrong (2026-12-21): loose exercise
names, cardio as reps, logging what was done, text the set parser can't read, and confirmations."""

from __future__ import annotations

import pytest
from factories import make_exercise
from test_coach_pending import fake_llm  # noqa: F401 (fixture)
from test_coach_tools import _live
from test_days import world  # noqa: F401 (fixture)

import fitos.wa.session_flow as sf
from fitos.catalog.service import search_loose
from fitos.coach import llm as llm_mod
from fitos.coach import tools
from fitos.core.db import session_scope
from fitos.core.models import PlannedItem
from fitos.training import assist
from fitos.training import service as tr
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


# ── logging what was done ───────────────────────────────────────────────────

def test_log_set_adds_a_missing_exercise(world, db):  # noqa: F811
    plan, ws = _live(db)
    tools.run(db, "log_set", {"sets": [{"reps": 8, "weight_kg": 50, "rir": 2}], "exercise_id": "bb_squat"})
    assert [s.exercise_id for s in ws.sets] == ["bb_squat"] and "bb_squat" in [i.exercise_id for i in plan.items]


def test_log_twice_adds_the_exercise_once(world, db):  # noqa: F811
    plan, ws = _live(db)
    for _ in range(2):
        tools.run(db, "log_set", {"sets": [{"reps": 8, "weight_kg": 50, "rir": 2}], "exercise_id": "bb_squat"})
    assert [i.exercise_id for i in plan.items].count("bb_squat") == 1 and len(ws.sets) == 2


def test_log_cardio_adds_the_machine(world, db):  # noqa: F811
    _elliptical(db)
    plan, ws = _live(db)
    tools.run(db, "log_cardio", {"minutes": 20, "exercise_id": "elliptical"})
    assert [(s.exercise_id, s.duration_s) for s in ws.sets] == [("elliptical", 1200)]


def test_log_cardio_after_the_workout_closed(world, db):  # noqa: F811
    _elliptical(db)
    plan, ws = _live(db)
    tr.finish_session(db, ws)
    tools.run(db, "log_cardio", {"minutes": 20, "exercise_id": "elliptical",
                                 "details": {"level": 8, "speed_kmh": None, "incline_pct": None, "steps": None,
                                             "distance_km": None}})
    tools.run(db, "log_set", {"sets": [{"reps": 10, "weight_kg": 24, "rir": 1}], "exercise_id": "db_curl"})
    assert ws.state == "completed" and {(s.exercise_id, s.duration_s or s.reps) for s in ws.sets} >= \
        {("elliptical", 1200), ("db_curl", 10)}
    cardio = next(s for s in ws.sets if s.exercise_id == "elliptical")
    assert cardio.extra == {"level": 8} and db.get(PlannedItem, cardio.planned_item_id).slot["duration_min"]


def test_add_set_puts_a_missing_exercise_in_the_plan(world, db):  # noqa: F811
    # found 2026-12-21: sets added to a closed workout for an exercise outside the plan had no planned item, so
    # after reopening the workout they vanished from the live view and its totals
    plan, ws = _live(db)
    tr.finish_session(db, ws)
    st = tr.add_set(db, ws, "bb_squat", 8, 50.0, 2)
    item = db.get(PlannedItem, st.planned_item_id)
    assert item.exercise_id == "bb_squat" and item.status == "done"


def test_log_without_any_workout_today_still_refuses(world, db):  # noqa: F811
    with pytest.raises(tools.ToolError):
        tools.run(db, "log_set", {"sets": [{"reps": 8, "weight_kg": 50}], "exercise_id": "bb_squat"})


def test_log_after_the_workout_closed_needs_the_exercise(world, db):  # noqa: F811
    plan, ws = _live(db)
    tr.finish_session(db, ws)
    with pytest.raises(tools.ToolError):
        tools.run(db, "log_set", {"sets": [{"reps": 8, "weight_kg": 50, "rir": 2}], "exercise_id": None})


# ── text the set parser can't read ──────────────────────────────────────────

async def test_unread_text_in_a_session_goes_to_the_coach(world, fake_llm, fake_wa):  # noqa: F811
    with session_scope() as db:
        _live(db)
    fake_llm.script = [llm_mod.fake_message([llm_mod.fake_text("Anotado: elíptica 20 min.")])]
    assert await sf.handle_text(0, "Hice elliptical 20min") == "coach"
    assert fake_llm.calls and "Hice elliptical 20min" in str(fake_llm.calls[0]["messages"])


async def test_unread_text_with_the_coach_off_gets_the_examples(world, fake_wa):  # noqa: F811
    with session_scope() as db:
        _live(db)
    assert await sf.handle_text(0, "Hice elliptical 20min") == "parse_fail"
