"""Changes asked to the coach in WhatsApp or the web chat wait for a yes; reading and logging don't."""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from test_days import world  # noqa: F401 (fixture)

import fitos.wa.session_flow as sf
from fitos.body import days
from fitos.coach import agent, pending
from fitos.coach import llm as llm_mod
from fitos.core import prefs
from fitos.core.db import session_scope
from fitos.core.models import ChatThread
from fitos.core.settings import get_settings
from fitos.core.timeutil import local_today, utcnow
from fitos.main import app
from fitos.training import service as tr

ITEMS = [{"exercise": "db_row", "sets": 3, "reps": [8, 12], "weight_kg": 30}]


@pytest.fixture
def fake_llm(monkeypatch):
    monkeypatch.setattr(get_settings(), "llm_mode", "fake")
    fake = llm_mod.FakeLLM()
    llm_mod.set_llm(fake)
    yield fake
    llm_mod.set_llm(None)


def _script(fake, *tool_calls, reply="¿Lo hago?"):
    fake.script = [llm_mod.fake_message([llm_mod.fake_tool_use(f"t{i}", n, a) for i, (n, a) in enumerate(tool_calls)]),
                   llm_mod.fake_message([llm_mod.fake_text(reply)])]


async def test_change_from_whatsapp_waits_for_yes(world, fake_llm, fake_wa):  # noqa: F811
    today, tomorrow = local_today(), local_today() + timedelta(days=1)
    with session_scope() as db:
        tr.put_custom_plan(db, today, "Espalda", ITEMS)
    _script(fake_llm, ("move_plan", {"from": today.isoformat(), "to": tomorrow.isoformat()}))
    assert await agent.coach_reply("pasa el plan de hoy a mañana", channel="wa") == "¿Lo hago?"
    result = fake_llm.calls[1]["messages"][-1]["content"][0]
    assert "PENDIENTE" in result["content"] and not result.get("is_error")
    with session_scope() as db:
        assert tr.plan_for(db, today).status == "proposed" and tr.plan_for(db, tomorrow) is None  # dry run left nothing
        assert [c["name"] for c in pending.get(db, "wa")["calls"]] == ["move_plan"]
    assert await sf.handle_text(0, "sí") == "coach_confirm"
    with session_scope() as db:
        assert tr.plan_for(db, today).status == "skipped" and tr.plan_for(db, tomorrow).focus_label == "Espalda"
        assert pending.get(db, "wa") is None


async def test_two_calls_confirm_together_and_roll_back_together(world, fake_llm, fake_wa):  # noqa: F811
    d3, d4 = local_today() + timedelta(days=3), local_today() + timedelta(days=4)
    _script(fake_llm, ("rest_day", {"date": d3.isoformat()}),
            ("put_day_plan", {"date": d4.isoformat(), "focus": "Pierna", "rationale": None,
                              "items": [{"exercise": "db_row", "sets": 3, "reps": None, "rir": None, "weight_kg": None,
                                         "minutes": None, "note": None}]}))
    await agent.coach_reply("descanso el 3 y pierna el 4", channel="wa")
    with session_scope() as db:
        p = pending.get(db, "wa")
        assert [c["name"] for c in p["calls"]] == ["rest_day", "put_day_plan"]
        p["calls"][1]["args"]["items"][0]["exercise"] = "nope"  # the catalog changed meanwhile
        prefs.set_(db, pending.PREF, p)
    assert await sf.handle_text(0, "si") == "coach_confirm_failed"
    with session_scope() as db:
        assert d3 not in days.between(db, d3, d3) and tr.plan_for(db, d4) is None  # nothing kept
        assert pending.get(db, "wa") is None
    assert "no cambié nada" in fake_wa.sent[-1].text if fake_wa.sent else True


async def test_no_drops_it_and_a_late_yes_says_expired(world, fake_llm, fake_wa):  # noqa: F811
    d3 = local_today() + timedelta(days=3)
    _script(fake_llm, ("rest_day", {"date": d3.isoformat()}))
    await agent.coach_reply("descanso el jueves", channel="wa")
    assert await sf.handle_text(0, "no") == "coach_cancel"
    with session_scope() as db:
        assert pending.get(db, "wa") is None and d3 not in days.between(db, d3, d3)
    _script(fake_llm, ("rest_day", {"date": d3.isoformat()}))
    await agent.coach_reply("descanso el jueves", channel="wa")
    with session_scope() as db:
        p = prefs.get(db, pending.PREF)
        prefs.set_(db, pending.PREF, {**p, "created_at": (utcnow() - timedelta(minutes=40)).isoformat()})
    assert await sf.handle_text(0, "sí") == "coach_expired"
    with session_scope() as db:
        assert d3 not in days.between(db, d3, d3)


async def test_si_without_a_proposal_works_as_today(world, fake_llm, fake_wa):  # noqa: F811
    with session_scope() as db:
        tr.put_custom_plan(db, local_today(), "Espalda", ITEMS)
    await sf.handle_text(0, "sí")  # before a session: starts today's plan, as always
    with session_scope() as db:
        assert tr.active_session(db) is not None
    assert await sf.handle_text(0, "sí") == "coach"  # during one: it reaches the coach


def test_web_confirm_and_cancel(world, fake_llm):  # noqa: F811
    d3 = local_today() + timedelta(days=3)
    with session_scope() as db:
        t = ChatThread(channel="web", day=local_today(), title="x")
        db.add(t)
        db.flush()
        tid = t.id
        pending.add(db, "web", tid, "turn1", "rest_day", {"date": d3.isoformat()}, "Dejar el día de descanso")
    with TestClient(app, follow_redirects=False) as c:
        page = c.get(f"/coach?t={tid}").text
        assert "/coach/confirmar" in page and "/coach/cancelar" in page
        r = c.post("/coach/confirmar", data={"thread_id": str(tid)})
        assert r.status_code == 303 and r.headers["location"] == f"/coach?t={tid}"
    with session_scope() as db:
        assert days.between(db, d3, d3)[d3].kind == "rest" and pending.get(db, "web") is None
        pending.add(db, "web", tid, "turn2", "rest_day", {"date": (d3 + timedelta(days=1)).isoformat()}, "x")
    with TestClient(app, follow_redirects=False) as c:
        assert c.post("/coach/cancelar", data={"thread_id": ""}).status_code == 303
    with session_scope() as db:
        assert pending.get(db, "web") is None
