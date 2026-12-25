"""Profile form: the days you can train are not how often you train, and a resolved injury stays resolved."""

from __future__ import annotations

import re

from fastapi.testclient import TestClient

from fitos.body import service as body
from fitos.coach import tools
from fitos.core.db import session_scope
from fitos.main import app
from fitos.training import service as tr

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _form(days=("mon", "tue", "thu", "fri"), **kw) -> dict:
    return {"sex": "male", "session_minutes": "60", **{f"day_{d}": "on" for d in days},
            **{f"time_{d}": "06:30" for d in DAYS}, **kw}


def _person(injuries=()) -> int:
    """An onboarded person on 4 days a week with a program; returns the program's id."""
    with session_scope() as db:
        prof = body.ensure_defaults(db)
        prof.onboarded, prof.injuries = True, list(injuries)
        return tr.ensure_program(db).id


def _checkbox(html: str, name: str) -> str:
    return re.search(rf'<input type="checkbox" name="{name}"[^>]*>', html).group(0)


KNEE = {"area": "knee", "severity": "leve", "active": False, "notes": "ya sin dolor"}


def test_a_resolved_injury_shows_unchecked_and_saving_keeps_it_resolved():
    _person([KNEE, {"area": "wrist", "severity": "leve", "active": True, "notes": "al empujar"}])
    with TestClient(app) as c:
        html = c.get("/perfil").text
        assert "checked" not in _checkbox(html, "inj_knee") and "checked" in _checkbox(html, "inj_wrist")
        c.post("/perfil", data=_form(inj_wrist="on", sev_wrist="leve", injnote_wrist="al empujar",
                                     sev_knee="leve", injnote_knee="ya sin dolor"))
    with session_scope() as db:
        prof = body.get_profile(db)
        assert body.injured_joints(prof) == {"wrist"} and KNEE in prof.injuries


def test_unchecking_an_injury_resolves_it_and_keeps_its_note():
    _person([{**KNEE, "active": True}])
    with TestClient(app) as c:
        c.post("/perfil", data=_form(sev_knee="leve", injnote_knee="ya sin dolor"))
        with session_scope() as db:
            assert body.get_profile(db).injuries == [KNEE]
        c.post("/perfil", data=_form(sev_knee="leve", injnote_knee=""))  # no note left: nothing to keep
    with session_scope() as db:
        assert body.get_profile(db).injuries == []


def test_the_coach_and_the_welcome_only_see_active_injuries():
    _person([KNEE])
    with session_scope() as db:
        assert tools.get_profile(db, {})["injuries"] == []
    with TestClient(app) as c:
        assert "checked" not in _checkbox(c.get("/bienvenida?paso=2").text, "inj_knee")
        c.post("/bienvenida/2", data={"primary_goal": "strength"})
    with session_scope() as db:
        assert body.get_profile(db).injuries == [KNEE]


def test_marking_every_day_keeps_the_weekly_target_and_the_program():
    prog_id = _person()
    with TestClient(app) as c:
        assert re.search(r'name="days_per_week"[^>]*value="4"', c.get("/perfil").text)
        c.post("/perfil", data=_form(DAYS, days_per_week="4", time_sat="07:00"))
    with session_scope() as db:
        prof = body.get_profile(db)
        assert len(prof.schedule) == 7 and prof.schedule["sat"]["time"] == "07:00"
        assert prof.days_per_week == 4 and tr.active_program(db).id == prog_id


def test_changing_the_weekly_target_rebuilds_the_program():
    prog_id = _person()
    with TestClient(app) as c:
        c.post("/perfil", data=_form(DAYS, days_per_week="3"))
    with session_scope() as db:
        assert body.get_profile(db).days_per_week == 3 and tr.active_program(db).id != prog_id


def test_the_weekly_target_never_exceeds_the_days_you_can_train():
    _person()
    with TestClient(app) as c:
        c.post("/perfil", data=_form(("mon", "thu"), days_per_week="4"))
    with session_scope() as db:
        assert body.get_profile(db).days_per_week == 2
