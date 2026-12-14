"""Evening summary: the day's workout, food and recovery in one WhatsApp message with a body-map picture.
All values are synthetic."""

from __future__ import annotations

import shutil
from datetime import timedelta
from types import SimpleNamespace

import pytest
from factories import log_session, make_catalog, make_profile
from fastapi.testclient import TestClient
from sqlalchemy import select

from fitos.body import photos
from fitos.body import service as body
from fitos.body.nutrition import DayIntake, Targets
from fitos.coach import llm as llm_mod
from fitos.core import prefs
from fitos.core.db import session_scope
from fitos.core.models import PlannedSession, WaMessage, WorkoutSession
from fitos.core.settings import get_settings
from fitos.core.timeutil import local_now, local_today, utcnow
from fitos.main import app
from fitos.training import evening
from fitos.training.evening import (
    EveningComment,
    coach_comment,
    evening_report,
    report_text,
    rule_notes,
    send_evening_summary,
)
from fitos.web.bodymap import MAP_COLORS, figures, rasterize, standalone_svg

TODAY = local_today()
AT_1930 = local_now().replace(hour=19, minute=30, second=0, microsecond=0)
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 100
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
        body.ensure_defaults(db).schedule = {}  # not a training day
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
    r = {"intake": DayIntake(TODAY, 3, 1500, 90, 150, 50, True), "targets": TARGETS, "longest_min": 130,
         "planned_min": 60, "sleep": 2, "energy": 3, "workouts": ["x"], "active": False}
    notes = rule_notes(r)
    assert len(notes) == 3 and "proteína" in notes[0].lower() and "kcal" in notes[1] and "min" in notes[2]
    r["intake"] = DayIntake(TODAY, 1, 600, 40, 60, 20, False)
    assert "fotos" in rule_notes(r)[0]
    r.update(intake=DayIntake(TODAY, 3, 2200, 170, 230, 70, True), longest_min=50)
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


def _fake_png(svg, out, **_k):
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(PNG)
    return True


def _sent() -> list[WaMessage]:
    with session_scope() as db:
        rows = db.scalars(select(WaMessage).where(WaMessage.handler == "evening").order_by(WaMessage.id)).all()
        return [SimpleNamespace(kind=m.kind, body=m.body, media=m.media) for m in rows]


@pytest.fixture
def data_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    return tmp_path


async def test_job_sends_image_with_caption(world, data_dir, monkeypatch):
    monkeypatch.setattr(evening, "rasterize", _fake_png)
    assert await send_evening_summary(AT_1930) == "enviado"
    [msg] = _sent()
    assert msg.kind == "image" and msg.body.startswith("🌙") and "💬" in msg.body  # rule notes: no LLM in tests
    assert msg.media["path"].endswith(f"evening-{TODAY.isoformat()}.png")


async def test_job_text_only_when_image_fails(world, data_dir, monkeypatch):
    monkeypatch.setattr(evening, "rasterize", lambda *a, **k: False)
    assert await send_evening_summary(AT_1930) == "enviado sin imagen"
    [msg] = _sent()
    assert msg.kind == "text" and msg.body.startswith("🌙")


async def test_job_uses_the_coach_comment(world, data_dir, monkeypatch, fake_llm):
    monkeypatch.setattr(evening, "rasterize", _fake_png)
    fake_llm.script.append(_answer("Buen día de pecho.\nMañana más proteína."))
    assert await send_evening_summary(AT_1930) == "enviado"
    assert "💬 Buen día de pecho.\n💬 Mañana más proteína." in _sent()[0].body


async def test_job_window_and_long_caption(world, data_dir, monkeypatch):
    assert await send_evening_summary(AT_1930 + timedelta(hours=4)) == "fuera de ventana (el proceso arrancó tarde)"
    with session_scope() as db:
        prefs.set_(db, "evening_summary_hour", "20:00")
    assert await send_evening_summary(AT_1930 + timedelta(hours=3, minutes=20)) != "fuera de ventana (el proceso arrancó tarde)"
    monkeypatch.setattr(evening, "rasterize", _fake_png)
    monkeypatch.setattr(evening, "report_text", lambda r, c: "🌙 *Balance del día* · x\n" + "x" * 1200)
    assert await send_evening_summary(AT_1930) == "enviado"
    image, text = _sent()[-2:]
    assert image.kind == "image" and len(image.body) < 100 and text.kind == "text" and len(text.body) > 1000


def test_settings_save_evening(world):
    with TestClient(app) as c:
        assert c.post("/ajustes", data={"evening_summary_hour": "20:00"}, follow_redirects=False).status_code == 303
        assert "evening_summary_enabled" in c.get("/ajustes").text
    with session_scope() as db:
        assert prefs.get(db, "evening_summary_hour") == "20:00" and prefs.get(db, "evening_summary_enabled") is False


# ── Final-review fixes ───────────────────────────────────────────────────────────────────────────────────
async def test_live_send_image_uses_the_file_type(tmp_path, monkeypatch):
    from fitos.wa.client import LiveWaha

    png = tmp_path / "map.png"
    png.write_bytes(PNG)
    w, seen = LiveWaha(), {}

    async def fake_post(path, body, timeout=20.0):
        seen.update(body)
        return {"id": "wamid.1"}

    monkeypatch.setattr(w, "_post", fake_post)
    await w.send_image("123@g.us", png, "cap")
    assert seen["file"]["mimetype"] == "image/png"


async def test_outbox_sends_the_caption_as_text_when_the_image_keeps_failing(tmp_path, fake_wa, monkeypatch):
    from fitos.wa import outbox

    png = tmp_path / "map.png"
    png.write_bytes(PNG)

    async def refuse(*_a, **_k):
        raise RuntimeError("image rejected")

    async def no_sleep(_s):
        return None

    monkeypatch.setattr(fake_wa, "send_image", refuse)
    monkeypatch.setattr(outbox.asyncio, "sleep", no_sleep)
    with session_scope() as db:
        mid = outbox.enqueue_media(db, "image", str(png), "🌙 balance", handler="evening").id
    for _ in range(outbox.MAX_ATTEMPTS):
        await outbox._send_one(mid)
    assert [(m.kind, m.text) for m in fake_wa.sent] == [("text", "🌙 balance")]
    with session_scope() as db:
        assert db.get(WaMessage, mid).status == "sent"


async def test_job_runs_in_the_background(world, data_dir, monkeypatch):
    import asyncio

    from fitos import jobs

    monkeypatch.setattr(evening, "rasterize", _fake_png)
    monkeypatch.setattr(evening, "local_now", lambda: AT_1930)
    assert await jobs.evening_summary() == "en segundo plano"  # the scheduler isn't held by the LLM call
    await asyncio.gather(*list(evening._tasks))
    assert _sent()[0].kind == "image"


def test_skipped_training_day_is_not_called_rest():
    with session_scope() as db:
        prof = body.ensure_defaults(db)
        prof.schedule = {["mon", "tue", "wed", "thu", "fri", "sat", "sun"][TODAY.weekday()]: {"time": "06:30"}}
        db.flush()
        assert "📋 Sin entreno registrado hoy" in report_text(evening_report(db, TODAY), [])
        db.add(PlannedSession(date=TODAY, focus_label="Pierna", status="proposed"))
        db.flush()
        text = report_text(evening_report(db, TODAY), [])
    assert "Pierna" in text and "😴" not in text


def test_duration_note_uses_the_longest_session(world_two):
    with session_scope() as db:
        for ws in db.scalars(select(WorkoutSession)).all():
            ws.ended_at = ws.started_at + timedelta(minutes=50)
        db.flush()
        r = evening_report(db, TODAY)
    assert r["longest_min"] == 50 and not any("min para un plan" in n for n in rule_notes(r))


async def test_job_text_only_when_the_picture_folder_fails(world, data_dir, monkeypatch):
    def broken(_on):
        raise PermissionError("read-only data dir")

    monkeypatch.setattr(evening, "_picture_path", broken)
    assert await send_evening_summary(AT_1930) == "enviado sin imagen"
