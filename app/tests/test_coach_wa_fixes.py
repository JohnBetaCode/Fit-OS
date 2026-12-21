"""What a real gym session in the WhatsApp group showed the coach getting wrong (2026-12-21): loose exercise
names, cardio as reps, logging what was done, text the set parser can't read, and confirmations."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from factories import make_exercise
from sqlalchemy import select
from test_coach_pending import _script, fake_llm  # noqa: F401 (fixture)
from test_coach_tools import _live
from test_days import world  # noqa: F401 (fixture)

import fitos.wa.session_flow as sf
from fitos.body import days
from fitos.catalog.service import search_loose
from fitos.coach import agent, pending, tools
from fitos.coach import llm as llm_mod
from fitos.core import prefs
from fitos.core.db import session_scope
from fitos.core.models import ChatThread, PlannedItem, WaMessage
from fitos.core.timeutil import local_today, utcnow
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


# ── confirmations ───────────────────────────────────────────────────────────

@pytest.mark.parametrize(("text", "said"), [
    ("Siiii hp", "yes"), ("daleee parce", "yes"), ("de una", "yes"), ("sisas", "yes"), ("nooo", "no"),
    ("listo", "yes"), ("si, todo", "yes"),
    ("sí, el primero", None), ("si pero con 40", None), ("no se", None)])
def test_classify_tolerant(text, said):
    assert pending.classify(text) == said


def _last_out() -> str:
    with session_scope() as db:
        return db.scalar(select(WaMessage.body).where(WaMessage.direction == "out").order_by(WaMessage.id.desc()))


def _cards(fake) -> list[str]:
    return [m["content"] for m in fake.calls[-1]["messages"] if m["role"] == "system"]


async def test_changes_add_up_across_turns_and_one_yes_applies_them(world, fake_llm, fake_wa):  # noqa: F811
    d1, d2 = local_today() + timedelta(days=2), local_today() + timedelta(days=3)
    _script(fake_llm, ("rest_day", {"date": d1.isoformat()}))
    await sf.handle_text(0, "descanso el " + d1.isoformat())
    _script(fake_llm, ("rest_day", {"date": d2.isoformat()}))
    await sf.handle_text(0, "y también el " + d2.isoformat())
    assert await sf.handle_text(0, "Siiii hp") == "coach_confirm"
    with session_scope() as db:
        assert {d1, d2} <= set(days.between(db, d1, d2))


async def test_pending_line_lists_every_pending_change(world, fake_llm, fake_wa):  # noqa: F811
    d1, d2 = local_today() + timedelta(days=2), local_today() + timedelta(days=3)
    _script(fake_llm, ("rest_day", {"date": d1.isoformat()}), reply="Listo, queda registrado.")
    await sf.handle_text(0, "descanso el " + d1.isoformat())
    _script(fake_llm, ("rest_day", {"date": d2.isoformat()}), reply="Va.")
    await sf.handle_text(0, "y también el " + d2.isoformat())
    out = _last_out()
    with session_scope() as db:
        summaries = [c["summary"] for c in pending.get(db, "wa")["calls"]]
    assert len(summaries) == 2 and out.startswith("Va.") and out.rstrip().endswith("(sí/no)")
    assert all(s in out.split("\n\n")[-1] for s in summaries)  # the code's line, not the model's words


async def test_the_same_change_twice_is_pending_once(world, fake_llm, fake_wa):  # noqa: F811
    d = local_today() + timedelta(days=2)
    for _ in range(2):
        _script(fake_llm, ("rest_day", {"date": d.isoformat()}))
        await sf.handle_text(0, "descanso el " + d.isoformat())
    with session_scope() as db:
        assert len(pending.get(db, "wa")["calls"]) == 1


async def test_the_card_says_what_the_last_yes_applied(world, fake_llm, fake_wa):  # noqa: F811
    d = local_today() + timedelta(days=2)
    _script(fake_llm, ("rest_day", {"date": d.isoformat()}))
    await sf.handle_text(0, "descanso el " + d.isoformat())
    with session_scope() as db:
        summary = pending.get(db, "wa")["calls"][0]["summary"]
    assert await sf.handle_text(0, "sí") == "coach_confirm"
    fake_llm.script = [llm_mod.fake_message([llm_mod.fake_text("Bien.")])]
    await agent.coach_reply("¿y ahora qué?", channel="wa")
    assert "aplicó" in _cards(fake_llm)[-1] and summary in _cards(fake_llm)[-1]
    assert "Pendiente" not in _last_out()
    fake_llm.script = [llm_mod.fake_message([llm_mod.fake_text("Bien.")])]
    await agent.coach_reply("¿y luego?", channel="wa")
    assert "aplicó" not in _cards(fake_llm)[-1]  # said once


async def test_another_message_keeps_the_proposal(world, fake_llm, fake_wa):  # noqa: F811
    d = local_today() + timedelta(days=2)
    _script(fake_llm, ("rest_day", {"date": d.isoformat()}))
    await sf.handle_text(0, "descanso el " + d.isoformat())
    await sf.handle_text(0, "estado")  # a command answered by the app, not the coach
    with session_scope() as db:
        assert pending.get(db, "wa") is not None  # kept...
    assert await sf.handle_text(0, "sí") != "coach_confirm"  # ...but a yes after another reply doesn't apply it
    with session_scope() as db:
        assert d not in days.between(db, d, d)
    fake_llm.script = [llm_mod.fake_message([llm_mod.fake_text("Sigue pendiente.")])]
    reply = await agent.coach_reply("¿qué tenía pendiente?", channel="wa")
    assert reply.startswith("Sigue pendiente.") and reply.rstrip().endswith("(sí/no)")
    assert await sf.handle_text(0, "sí") == "coach_confirm"  # listed again: now a yes applies it
    with session_scope() as db:
        assert days.between(db, d, d)[d].kind == "rest"



# ── review fixes ────────────────────────────────────────────────────────────

def _web_thread() -> int:
    with session_scope() as db:
        t = ChatThread(channel="web", day=local_today(), title="x")
        db.add(t)
        db.flush()
        return t.id


async def test_a_web_yes_in_another_conversation_applies_nothing(world, fake_llm):  # noqa: F811
    from fitos.web.routes_main import _coach_answer

    a, b = _web_thread(), _web_thread()
    d = local_today() + timedelta(days=2)
    _script(fake_llm, ("rest_day", {"date": d.isoformat()}))
    await agent.coach_reply("descanso", channel="web", thread_id=a)
    fake_llm.script = [llm_mod.fake_message([llm_mod.fake_text("Vas bien.")])]
    reply = await agent.coach_reply("¿cómo voy en press?", channel="web", thread_id=b)
    assert "⏳" not in reply and "descanso" not in _cards(fake_llm)[-1].lower()
    assert _coach_answer(b, "sí") is False
    with session_scope() as db:
        assert d not in days.between(db, d, d)
    assert _coach_answer(a, "sí") is True  # in its own conversation the list is shown: a yes applies it
    with session_scope() as db:
        assert days.between(db, d, d)[d].kind == "rest"


async def test_listo_in_a_workout_moves_on_instead_of_confirming(world, fake_llm, fake_wa):  # noqa: F811
    with session_scope() as db:
        _live(db)
    d = local_today() + timedelta(days=2)
    _script(fake_llm, ("rest_day", {"date": d.isoformat()}))
    await agent.coach_reply("descanso", channel="wa")
    assert await sf.handle_text(0, "listo") != "coach_confirm"
    with session_scope() as db:
        assert d not in days.between(db, d, d) and pending.get(db, "wa") is not None


async def test_a_change_that_no_longer_applies_doesnt_block_a_new_one(world, fake_llm, fake_wa):  # noqa: F811
    today, tomorrow = local_today(), local_today() + timedelta(days=1)
    with session_scope() as db:
        tr.put_custom_plan(db, today, "Espalda", [{"exercise": "db_row", "sets": 3, "reps": [8, 12], "weight_kg": 30}])
    _script(fake_llm, ("move_plan", {"from": today.isoformat(), "to": tomorrow.isoformat()}))
    await agent.coach_reply("pasa el plan a mañana", channel="wa")
    with session_scope() as db:
        tr.start_session(db, tr.plan_for(db, today))  # started anyway: the move can't happen now
    d = local_today() + timedelta(days=3)
    _script(fake_llm, ("rest_day", {"date": d.isoformat()}))
    await agent.coach_reply("descanso el " + d.isoformat(), channel="wa")
    result = fake_llm.calls[-1]["messages"][-1]["content"][0]
    assert not result.get("is_error") and "PENDIENTE" in result["content"]
    with session_scope() as db:
        assert [c["name"] for c in pending.get(db, "wa")["calls"]] == ["rest_day"]


async def test_a_no_with_a_correction_drops_the_wrong_change(world, fake_llm, fake_wa):  # noqa: F811
    d1, d2 = local_today() + timedelta(days=2), local_today() + timedelta(days=3)
    _script(fake_llm, ("rest_day", {"date": d1.isoformat()}))
    await agent.coach_reply("descanso", channel="wa")
    _script(fake_llm, ("rest_day", {"date": d2.isoformat()}))
    await sf.handle_text(0, "no, mejor el otro día")
    assert "descartó" in _cards(fake_llm)[-1]  # the coach hears its first idea was dropped
    assert await sf.handle_text(0, "sí") == "coach_confirm"
    with session_scope() as db:
        assert d1 not in days.between(db, d1, d2) and d2 in days.between(db, d1, d2)


async def test_the_outcome_survives_the_rpe_prompt(world, fake_llm, fake_wa):  # noqa: F811
    with session_scope() as db:
        _live(db)
    d = local_today() + timedelta(days=2)
    _script(fake_llm, ("rest_day", {"date": d.isoformat()}))
    await agent.coach_reply("descanso", channel="wa")
    assert await sf.handle_text(0, "sí") == "coach_confirm"
    await sf.handle_text(0, "fin")
    await sf.handle_text(0, "8")
    fake_llm.script = [llm_mod.fake_message([llm_mod.fake_text("Bien.")])]
    await agent.coach_reply("¿qué tal?", channel="wa")
    assert "aplicó" in _cards(fake_llm)[-1] and "del usuario" in _cards(fake_llm)[-1]


async def test_a_proposal_from_before_the_upgrade_still_takes_a_yes(world, fake_llm, fake_wa):  # noqa: F811
    d = local_today() + timedelta(days=2)
    with session_scope() as db:  # the shape the previous version stored: no "armed"
        prefs.set_(db, pending.PREF, {"turn_id": "t", "channel": "wa", "thread_id": None,
                                      "created_at": utcnow().isoformat(),
                                      "calls": [{"name": "rest_day", "args": {"date": d.isoformat()}, "summary": "x"}]})
    assert await sf.handle_text(0, "sí") == "coach_confirm"


async def test_listing_the_changes_again_refreshes_their_time(world, fake_llm, fake_wa):  # noqa: F811
    d = local_today() + timedelta(days=2)
    with session_scope() as db:
        pending.add(db, "wa", None, "t", "rest_day", {"date": d.isoformat()}, "x")
        p = prefs.get(db, pending.PREF)
        prefs.set_(db, pending.PREF, {**p, "created_at": (utcnow() - timedelta(minutes=25)).isoformat()})
    fake_llm.script = [llm_mod.fake_message([llm_mod.fake_text("Sigue pendiente.")])]
    await agent.coach_reply("¿qué falta?", channel="wa")  # lists it again
    with session_scope() as db:
        shown = datetime.fromisoformat(prefs.get(db, pending.PREF)["created_at"])
    assert utcnow() - shown < timedelta(minutes=1)  # the 30 minutes count from the last time it was shown


def test_the_prompt_lets_the_coach_confirm_what_it_logged():
    from fitos.coach.prompts import SYSTEM_PROMPTS

    assert "log_set" in SYSTEM_PROMPTS["es"] and "registrados al instante" in SYSTEM_PROMPTS["es"]
    assert "logged at once" in SYSTEM_PROMPTS["en"]
