"""An injury doesn't stay marked forever: Fit-OS asks, and a mild one nobody confirms unmarks itself."""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_days import say, world  # noqa: F401 - the shared fixture and the WhatsApp helper

from fitos import jobs
from fitos.body import days, injuries
from fitos.body import service as body
from fitos.core.db import session_scope
from fitos.core.models import AuditLog
from fitos.core.timeutil import local_today
from fitos.main import app


def _injury(area="knee", severity="leve", ago: int | None = 0, **kw) -> dict:
    since = {} if ago is None else {"since": (local_today() - timedelta(days=ago)).isoformat()}
    return {"area": area, "severity": severity, "active": True, "notes": "al bajar", **since, **kw}


def _set(*items: dict) -> None:
    with session_scope() as db:
        prof = body.ensure_defaults(db)
        prof.onboarded, prof.injuries = True, list(items)


def _get() -> list[dict]:
    with session_scope() as db:
        return body.get_profile(db).injuries


def _due() -> list[str]:
    with session_scope() as db:
        return [d.area for d in injuries.due(body.get_profile(db), local_today())]


@pytest.mark.parametrize(("severity", "ago", "asked"), [
    ("leve", 1, False), ("leve", 2, True), ("moderada", 6, False), ("moderada", 7, True),
    ("fuerte", 13, False), ("fuerte", 14, True), ("leve", None, False)])
def test_asks_sooner_the_milder_it_is(severity, ago, asked):
    _set(_injury(severity=severity, ago=ago))
    assert _due() == (["knee"] if asked else [])


def test_marking_an_injury_dates_it_and_saving_again_keeps_the_date():
    _set()
    form = {"sex": "male", "session_minutes": "60", "day_mon": "on", "inj_knee": "on", "sev_knee": "leve"}
    with TestClient(app) as c:
        c.post("/perfil", data=form)
        assert _get()[0]["since"] == local_today().isoformat()
        _set(_injury(ago=3))
        c.post("/perfil", data=form)
    assert _get()[0]["since"] == (local_today() - timedelta(days=3)).isoformat()


async def test_the_day_close_unmarks_only_mild_ones_nobody_confirmed():
    _set(_injury("knee", ago=5), _injury("wrist", ago=4), _injury("hip", "fuerte", ago=60),
         _injury("elbow", ago=9, checked=(local_today() - timedelta(days=1)).isoformat()), _injury("ankle", ago=None))
    await jobs.day_close()
    with session_scope() as db:
        prof = body.get_profile(db)
        assert body.injured_joints(prof) == {"wrist", "hip", "elbow", "ankle"}
        by_area = {i["area"]: i for i in prof.injuries}
        assert by_area["knee"]["notes"] == "al bajar"
        assert by_area["ankle"]["since"] == local_today().isoformat()  # an old one without a date starts counting
        assert db.scalar(select(AuditLog).where(AuditLog.tool == "resolve_injury")).actor == "system"


def test_today_asks_and_both_answers_work():
    _set(_injury("knee", ago=3), _injury("hip", "fuerte", ago=20))
    with TestClient(app) as c:
        html = c.get("/").text
        assert html.count('action="/hoy/molestia"') == 2 and "hace 3 días" in html
        assert html.count("se desmarca sola") == 1  # a strong one never does
        c.post("/hoy/molestia", data={"area": "hip", "still": "1"})
        r = c.post("/hoy/molestia", data={"area": "knee", "still": ""}, follow_redirects=False)
        assert r.status_code == 303 and 'action="/hoy/molestia"' not in c.get("/").text
    hip = next(i for i in _get() if i["area"] == "hip")
    assert hip["active"] and hip["checked"] == local_today().isoformat()
    with session_scope() as db:
        assert body.injured_joints(body.get_profile(db)) == {"hip"}


async def test_better_over_whatsapp_answers_what_was_asked(world, fake_wa):  # noqa: F811
    _set(_injury("knee", ago=3), _injury("wrist", "fuerte", ago=3))
    with session_scope() as db:
        assert "Rodilla" in injuries.morning_line(db, local_today())
    assert "Rodilla" in (await say("ya estoy bien", fake_wa))[0]
    with session_scope() as db:
        assert body.injured_joints(body.get_profile(db)) == {"wrist"}
        assert injuries.morning_line(db, local_today()) is None


async def test_better_after_being_sick_is_about_the_sickness(world, fake_wa):  # noqa: F811
    _set(_injury("knee", ago=3))
    with session_scope() as db:
        days.mark(db, local_today() - timedelta(days=1), "sick")
    assert "baja ~10 %" in (await say("ya estoy bien", fake_wa))[0]
    assert _due() == ["knee"]
