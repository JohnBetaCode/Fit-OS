"""Minor gaps the 2026-12-21 reviews left open: ambiguous yes/no, repeated moves, outcomes across channels, any
other message disarming a listed proposal, sub-minute cardio, stop-word searches, cardio audit snapshots."""

from __future__ import annotations

from datetime import timedelta

import pytest
from test_coach_pending import _script, fake_llm  # noqa: F401 (fixture)
from test_days import world  # noqa: F401 (fixture)

import fitos.wa.session_flow as sf
from fitos.coach import pending
from fitos.core import prefs
from fitos.core.db import session_scope
from fitos.core.timeutil import local_today
from fitos.wa.outbox import enqueue_text

# ── yes/no that isn't one ───────────────────────────────────────────────────


@pytest.mark.parametrize(("text", "said"), [
    ("si una", None), ("no todos", None), ("no todo", None), ("si no", None), ("dale de una", "yes"),
    ("no gracias", "no"), ("si todos", "yes")])
def test_ambiguous_replies_go_to_the_coach(text, said):
    assert pending.classify(text) == said


def test_not_all_is_not_a_rejection_of_all():
    assert not pending.rejects("no todos") and pending.rejects("no, el de máquina")


# ── the list ────────────────────────────────────────────────────────────────


def test_two_moves_in_one_turn_stay_two(db):
    up = {"planned_item_id": 7, "direction": "up"}
    pending.add(db, "wa", None, "turn1", "move_exercise", up, "Subir X")
    pending.add(db, "wa", None, "turn1", "move_exercise", up, "Subir X")
    assert len(pending.get(db, "wa")["calls"]) == 2
    pending.add(db, "wa", None, "turn2", "move_exercise", up, "Subir X")  # proposed again later: same change
    assert len(pending.get(db, "wa")["calls"]) == 2


def test_a_new_proposal_doesnt_inherit_another_channels_outcome(db):
    prefs.set_(db, pending.PREF, {"channel": "web", "last": {"said": "yes", "items": ["Algo"], "error": None}})
    pending.add(db, "wa", None, "turn1", "rest_day", {"date": "2030-01-01"}, "Descanso")
    assert pending.take_outcome(db, "wa") is None


async def test_any_other_message_after_the_list_disarms_it(world, fake_llm, fake_wa):  # noqa: F811
    d = local_today() + timedelta(days=2)
    _script(fake_llm, ("rest_day", {"date": d.isoformat()}))
    await sf.handle_text(0, "descanso el " + d.isoformat())
    with session_scope() as db:
        assert pending.get(db, "wa")["armed"]
        enqueue_text(db, "Recordatorio: hoy toca pierna", handler="reminder")  # e.g. the scheduler
    assert await sf.handle_text(0, "sí") != "coach_confirm"
    with session_scope() as db:
        assert pending.get(db, "wa") is not None  # kept for the next coach reply


# ── cardio minutes, search, audit ───────────────────────────────────────────


def test_under_a_minute_of_cardio_is_refused_not_turned_into_the_default(world, db):  # noqa: F811
    from test_coach_tools import _live
    from test_coach_wa_fixes import _elliptical

    from fitos.coach import tools

    _elliptical(db)
    _live(db)
    with pytest.raises(tools.ToolError):
        tools.run(db, "add_exercise", {"exercise_id": "elliptical", "weight_kg": 0, "minutes": 0.3})


def test_only_stop_words_with_a_muscle_browses_the_muscle(world, db):  # noqa: F811
    from fitos.catalog.service import search_loose

    rows = search_loose(db, "de la", muscle="biceps")
    assert rows and all(ex.primary_muscle == "biceps" for ex in rows)
    assert search_loose(db, "de la en") == []


def test_cardio_logged_after_the_workout_closed_is_audited_with_its_details(world, db):  # noqa: F811
    from sqlalchemy import select
    from test_coach_tools import _live
    from test_coach_wa_fixes import _elliptical

    from fitos.coach import tools
    from fitos.core.models import AuditLog
    from fitos.training import service as tr

    _elliptical(db)
    plan, ws = _live(db)
    tr.finish_session(db, ws)
    tools.run(db, "log_cardio", {"minutes": 20, "exercise_id": "elliptical",
                                 "details": {"level": 8, "speed_kmh": None, "incline_pct": None, "steps": None,
                                             "distance_km": None}})
    audit = db.scalars(select(AuditLog).where(AuditLog.tool == "web_add_set")).all()[-1]
    assert audit.after["extra"] == {"level": 8}


# ── budget, pictures ────────────────────────────────────────────────────────


def test_the_monthly_spend_survives_a_reset_from_another_thread(monkeypatch):
    """A web turn reads the cache while a finished call clears it: it must not raise KeyError."""
    import time

    from fitos.coach import llm

    class ClearedMidRead(dict):
        def __bool__(self):
            self.clear()  # the other thread's reset lands between the check and the read
            return True

    monkeypatch.setattr(llm, "_month_cache", ClearedMidRead(total=1.25, until=time.monotonic() + 60))
    assert llm.spent_month_usd() == 1.25


# ── final review ────────────────────────────────────────────────────────────


async def test_two_moves_asked_in_one_message_stay_two_through_the_coach(world, fake_llm, fake_wa):  # noqa: F811
    from test_coach_tools import _live

    from fitos.coach import agent

    with session_scope() as db:
        plan, _ws = _live(db)
        third = plan.items[2].id
    up = {"planned_item_id": third, "direction": "up"}
    _script(fake_llm, ("move_exercise", up), ("move_exercise", up))
    await agent.coach_reply("súbelo dos puestos", channel="wa")
    with session_scope() as db:
        assert len(pending.get(db, "wa")["calls"]) == 2


def test_dropping_one_of_two_equal_calls_keeps_the_other(db):
    up = {"planned_item_id": 7, "direction": "up"}
    for _ in range(2):
        pending.add(db, "wa", None, "turn1", "move_exercise", up, "Subir X")
    pending.drop(db, "wa", [pending.get(db, "wa")["calls"][1]])
    assert len(pending.get(db, "wa")["calls"]) == 1


@pytest.mark.parametrize("text", ["no, todo bien así", "no, déjalo todo igual", "no va"])
def test_a_no_about_everything_still_rejects(text):
    assert pending.classify(text) == "no" or pending.rejects(text)


@pytest.mark.parametrize(("text", "said"), [("no va", "no"), ("no vale", "no"), ("no ok", "no")])
def test_short_refusals_stay_a_plain_no(text, said):
    assert pending.classify(text) == said


async def test_the_rest_timer_doesnt_disarm_the_list(world, fake_llm, fake_wa):  # noqa: F811
    d = local_today() + timedelta(days=2)
    _script(fake_llm, ("rest_day", {"date": d.isoformat()}))
    await sf.handle_text(0, "descanso el " + d.isoformat())
    with session_scope() as db:
        enqueue_text(db, "⏱️ Descanso listo", handler="rest")  # informational, asks nothing
    assert await sf.handle_text(0, "sí") == "coach_confirm"


def test_cardio_details_from_the_coach_take_zero_as_not_given(world, db):  # noqa: F811
    from test_coach_tools import _live
    from test_coach_wa_fixes import _elliptical

    from fitos.coach import tools

    _elliptical(db)
    plan, ws = _live(db)
    tools.run(db, "log_cardio", {"minutes": 20, "exercise_id": "elliptical",
                                 "details": {"level": 8, "speed_kmh": 0, "incline_pct": 0, "steps": 0,
                                             "distance_km": 0}})
    assert next(s for s in ws.sets if s.exercise_id == "elliptical").extra == {"level": 8}
