"""Evening summary: the day's workout, food and recovery in one WhatsApp message with a body-map picture.
All values are synthetic."""

from __future__ import annotations

import shutil
from datetime import timedelta
from types import SimpleNamespace

import pytest
from factories import log_session, make_catalog, make_profile

from fitos.body import photos
from fitos.body import service as body
from fitos.body.nutrition import DayIntake, Targets
from fitos.coach import llm as llm_mod
from fitos.core.db import session_scope
from fitos.core.settings import get_settings
from fitos.core.timeutil import local_today, utcnow
from fitos.training.evening import EveningComment, coach_comment, evening_report, report_text, rule_notes
from fitos.web.bodymap import MAP_COLORS, figures, rasterize, standalone_svg

TODAY = local_today()
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 2000
TARGETS = Targets(kcal=2250, protein_g=165, carbs_g=235, fat_g=75, protein_per_meal_g=40, tdee=2250,
                  tdee_source="formula", tdee_days=0, weight_kg=80.0, weight_on=TODAY, goal="recomp")


def _meal(db, kcal: int, p: int, c: int, f: int) -> None:
    ph = photos.save(db, JPEG, "image/jpeg", taken_on=TODAY, kind="meal")
    photos.update(db, ph, analysis=f"Nota: 7/10 · comida\nEstimado: ~{kcal} kcal · proteína ~{p} g · "
                                   f"carbohidrato ~{c} g · grasa ~{f} g.")


def _setup(db, sessions: int = 1, state: str = "completed") -> None:
    make_catalog(db)
    make_profile(db, sex="male", days_per_week=4, onboarded=True, injuries=[], disliked_exercise_ids=[])
    body.log_metric(db, "weight_kg", 80.0, TODAY - timedelta(days=1))
    body.log_metric(db, "bmr_kcal", 1800.0, TODAY - timedelta(days=1))
    for i in range(sessions):
        ws = log_session(db, TODAY, "bb_bench", [(8, 70, 2)] * 4,
                         started_at=utcnow() - timedelta(hours=3 - i))
        ws.state = state
    for kcal, p, c, f in ((600, 35, 50, 25), (450, 35, 50, 10), (700, 50, 70, 20)):
        _meal(db, kcal, p, c, f)


@pytest.fixture
def world():
    with session_scope() as db:
        _setup(db)


@pytest.fixture
def world_active():
    with session_scope() as db:
        _setup(db, state="active")


@pytest.fixture
def world_two():
    with session_scope() as db:
        _setup(db, sessions=2)


def test_standalone_svg_is_literal():
    figs = figures("male", {"chest": MAP_COLORS["fatigued"]}, {}, {"chest": 1.0})
    svg = standalone_svg(figs)
    assert svg.startswith("<svg") and 'viewBox="0 0 1448 1448"' in svg
    assert MAP_COLORS["fatigued"] in svg and MAP_COLORS["none"] in svg and MAP_COLORS["sil"] in svg
    assert "var(" not in svg and "<text" not in svg


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="no ffmpeg")
def test_rasterize_writes_png(tmp_path):
    out = tmp_path / "r" / "map.png"
    assert rasterize(standalone_svg(figures("female", {}, {}, {})), out) is True
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_rasterize_fails_softly(tmp_path, monkeypatch):
    assert rasterize("<svg not really", tmp_path / "bad.png") is False
    monkeypatch.setattr(shutil, "which", lambda _n: None)
    assert rasterize(standalone_svg(figures("male", {}, {}, {})), tmp_path / "x.png") is False


def test_report_with_workout_and_meals(world):
    with session_scope() as db:
        r = evening_report(db, TODAY)
        text = report_text(r, [])
    assert len(r["workouts"]) == 1 and not r["active"] and r["intake"].meals == 3 and r["targets"] is not None
    assert text.startswith("🌙 *Balance del día*") and "Sesión cerrada" in text and "3 comidas" in text
    assert "1750 / " in text and ("🔴 Fatigado:" in text or "🟠 Recuperando:" in text)


def test_rest_day_without_meals_or_targets():
    with session_scope() as db:
        body.ensure_defaults(db)
        r = evening_report(db, TODAY)
        text = report_text(r, rule_notes(r))
    assert r["workouts"] == [] and r["targets"] is None
    assert "😴 Día de descanso" in text and "🍽️ Sin fotos de comida hoy" in text
    assert "💬" in text  # the missing-photos note


def test_active_session_is_not_reported_as_done(world_active):
    with session_scope() as db:
        r = evening_report(db, TODAY)
        text = report_text(r, [])
    assert r["active"] and r["workouts"] == [] and "⏳ Entreno en curso" in text


def test_two_sessions_same_day(world_two):
    with session_scope() as db:
        assert len(evening_report(db, TODAY)["workouts"]) == 2


def test_rule_notes_order_and_cap():
    r = {"intake": DayIntake(TODAY, 3, 1500, 90, 150, 50, True), "targets": TARGETS, "session_min": 130,
         "planned_min": 60, "sleep": 2, "energy": 3, "workouts": ["x"], "active": False}
    notes = rule_notes(r)
    assert len(notes) == 3 and "proteína" in notes[0].lower() and "kcal" in notes[1] and "min" in notes[2]
    r["intake"] = DayIntake(TODAY, 1, 600, 40, 60, 20, False)
    assert "fotos" in rule_notes(r)[0]
    r.update(intake=DayIntake(TODAY, 3, 2200, 170, 230, 70, True), session_min=50)
    assert len(rule_notes(r)) == 1 and "2/5" in rule_notes(r)[0]  # only the sleep note is left


@pytest.fixture
def fake_llm(monkeypatch):
    monkeypatch.setattr(get_settings(), "llm_mode", "fake")
    fake = llm_mod.FakeLLM()
    llm_mod.set_llm(fake)
    yield fake
    llm_mod.set_llm(None)


def _answer(comment: str | None, stop: str = "end_turn") -> SimpleNamespace:
    out = EveningComment(comment=comment) if comment is not None else None
    return SimpleNamespace(stop_reason=stop, usage=None, parsed_output=out)


async def test_comment_none_without_llm():
    assert await coach_comment("x") is None  # LLM_MODE=off in tests


async def test_comment_from_llm(fake_llm):
    fake_llm.script.append(_answer("Uno\n\nDos\nTres\nCuatro"))
    assert await coach_comment("x") == ["Uno", "Dos", "Tres"]
    assert fake_llm.calls[-1]["purpose"] == "evening_summary"


async def test_comment_falls_back_on_bad_answers(fake_llm, monkeypatch):
    fake_llm.script.append(_answer("   "))
    assert await coach_comment("x") is None
    fake_llm.script.append(_answer(None, stop="refusal"))
    assert await coach_comment("x") is None

    async def boom(*_a, **_k):
        raise RuntimeError("api down")

    monkeypatch.setattr(fake_llm, "parse", boom)
    assert await coach_comment("x") is None
