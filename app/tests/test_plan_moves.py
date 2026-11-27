"""Moving a day's plan and marking rest days (what "pasa el plan de hoy a mañana" and "mañana descanso" do)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from test_days import world  # noqa: F401 (fixture)

import fitos.wa.session_flow as sf
from fitos.body import days
from fitos.core.db import session_scope
from fitos.core.timeutil import local_now, local_today
from fitos.training import service as tr

ITEMS = [{"exercise": "db_row", "sets": 4, "reps": [8, 12], "weight_kg": 30, "note": "24 nov: 28 × 12"},
         {"exercise": "goblet_squat", "minutes": [10, 10], "sets": 1}]


def test_move_copies_the_plan_and_rests_the_source(world):  # noqa: F811
    d = local_today()
    with session_scope() as db:
        prog = tr.active_program(db)
        src = tr.put_custom_plan(db, d, "Espalda", ITEMS, rationale="porque sí")
        src.program_day_id = prog.days[1].id
        new = tr.move_plan(db, d, d + timedelta(days=1))
        assert new.date == d + timedelta(days=1) and new.program_day_id == prog.days[1].id
        assert [i.exercise_id for i in new.items] == ["db_row", "goblet_squat"]
        assert new.items[0].target_weight_kg == 30 and new.items[0].target_note == "24 nov: 28 × 12"
        assert new.items[1].slot["duration_min"] == [10, 10] and new.focus_label == "Espalda"
        assert src.status == "skipped" and tr.plan_for(db, d + timedelta(days=1)).id == new.id


def test_move_replaces_a_proposed_target_and_refuses_bad_cases(world):  # noqa: F811
    d = local_today()
    with session_scope() as db:
        tr.put_custom_plan(db, d, "Espalda", ITEMS)
        old = tr.put_custom_plan(db, d + timedelta(days=1), "Pierna", ITEMS[:1])
        new = tr.move_plan(db, d, d + timedelta(days=1))
        assert old.status == "replaced" and new.focus_label == "Espalda"
        with pytest.raises(ValueError):
            tr.move_plan(db, d + timedelta(days=1), d - timedelta(days=1))  # into the past
        with pytest.raises(ValueError):
            tr.move_plan(db, d + timedelta(days=5), d + timedelta(days=6))  # nothing to move
        tr.put_custom_plan(db, d + timedelta(days=3), "Pecho", ITEMS)
        ws = tr.start_session(db, tr.plan_for(db, d + timedelta(days=1)))
        with pytest.raises(ValueError):
            tr.move_plan(db, d + timedelta(days=1), d + timedelta(days=2))  # it already started
        tr.finish_session(db, ws)
        with pytest.raises(ValueError):
            tr.move_plan(db, d + timedelta(days=3), d + timedelta(days=1))  # target completed


def test_rest_day_skips_a_plan_or_marks_an_empty_day(world):  # noqa: F811
    d = local_today()
    with session_scope() as db:
        tr.put_custom_plan(db, d + timedelta(days=1), "Espalda", ITEMS)
        assert tr.rest_day(db, d + timedelta(days=1)) == "skipped"
        assert tr.plan_for(db, d + timedelta(days=1)).status == "skipped"
        assert tr.rest_day(db, d + timedelta(days=2)) == "marked"
        assert days.between(db, d + timedelta(days=2), d + timedelta(days=2))[d + timedelta(days=2)].kind == "rest"
        assert days.label("rest") == "Descanso"


async def test_morning_message_skips_a_rest_day(world, fake_wa, monkeypatch):  # noqa: F811
    now = local_now().replace(hour=7, minute=0)
    monkeypatch.setattr(sf, "local_now", lambda: now)
    with session_scope() as db:
        tr.rest_day(db, now.date())
    assert "Descanso" in await sf.send_morning_plan()


def test_a_plan_on_a_rest_day_clears_the_rest_mark(world):  # noqa: F811
    d = local_today() + timedelta(days=2)
    with session_scope() as db:
        tr.rest_day(db, d)
        tr.put_custom_plan(db, local_today() + timedelta(days=1), "Espalda", ITEMS)
        tr.move_plan(db, local_today() + timedelta(days=1), d)
        assert d not in days.between(db, d, d)
        tr.rest_day(db, d + timedelta(days=1))
        tr.put_custom_plan(db, d + timedelta(days=1), "Pierna", ITEMS)
        assert d + timedelta(days=1) not in days.between(db, d + timedelta(days=1), d + timedelta(days=1))
