"""Pictures to the WhatsApp coach: photos it can file, meal estimates Nutrition reads, images resent identically."""

from __future__ import annotations

import shutil
import subprocess

import pytest

from fitos.body import photos
from fitos.core.settings import get_settings

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 2000  # synthetic: a JPEG header, not a decodable picture

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


@pytest.fixture(autouse=True)
def data_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    return tmp_path


def _png(w: int, h: int) -> bytes:
    """A synthetic picture (a flat colour) made by ffmpeg."""
    return subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=c=0x336699:s={w}x{h}",
                           "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"],
                          capture_output=True, check=True).stdout


def _jpeg_size(b: bytes) -> tuple[int, int]:
    """(width, height) from a JPEG's SOF marker."""
    i = 2
    while i < len(b):
        marker, length = b[i + 1], int.from_bytes(b[i + 2:i + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2):
            return int.from_bytes(b[i + 7:i + 9], "big"), int.from_bytes(b[i + 5:i + 7], "big")
        i += 2 + length
    raise ValueError("no SOF marker")


# ── Task 1: photos ──────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("caption", "local"), [
    ("progreso", True), ("progreso semana 3", True), ("frente", True), ("perfil espalda", True),
    ("foto", True), ("progress photo", True), ("", False), ("comida", False),
    ("maquina de espalda 40 kg", False), ("foto de esta maquina", False), ("que es esto", False)])
def test_what_stays_local(caption, local):
    assert photos.stays_local(caption) is local


def test_estimate_round_trips_through_the_meal_card():
    text = photos.format_estimate(score=7, label="almuerzo", dish="Cerdo con garbanzos", kcal=865, protein_g=71,
                                  carbs_g=58, fat_g=41, good="Mucha proteína.", improve="Medio aguacate basta.")
    card = photos.meal_card(text)
    assert (card.score, card.kcal, card.protein_g, card.carbs_g, card.fat_g) == (7, 865, 71, 58, 41)
    assert text.splitlines()[0] == "Nota: 7/10 · almuerzo"


def test_estimate_in_english_still_reads(monkeypatch):
    from fitos.i18n import set_lang

    set_lang("en")
    text = photos.format_estimate(score=6.5, label="lunch", dish="Rice", kcal=500, protein_g=20, carbs_g=80,
                                  fat_g=10, good="Fine.", improve="More protein.")
    card = photos.meal_card(text)
    assert text.splitlines()[0] == "Score: 6.5/10 · lunch"
    assert (card.score, card.kcal, card.protein_g, card.carbs_g, card.fat_g) == (6.5, 500, 20, 80, 10)


def test_inbox_photos_stay_out_of_the_galleries(db):
    ph = photos.save(db, JPEG, "image/jpeg", source="wa", kind="inbox")
    assert photos.by_date(db, "body") == [] and photos.by_date(db, "meal") == []
    photos.update(db, ph, kind="meal")
    assert photos.by_date(db, "meal")[0][1] == [ph]


@needs_ffmpeg
def test_llm_copy_is_a_small_jpeg_made_once(db):
    ph = photos.save(db, _png(3000, 2000), "image/png", kind="inbox")
    a, b = photos.llm_jpeg(ph), photos.llm_jpeg(ph)
    assert a == b and a[:3] == b"\xff\xd8\xff" and max(_jpeg_size(a)) <= 1568
    copies = list(photos.photos_dir().rglob("*.llm.jpg"))
    assert len(copies) == 1 and (copies[0].stat().st_mode & 0o777) == 0o600
    photos.delete(db, ph)
    assert not any(photos.photos_dir().rglob("*.llm.jpg"))


def test_llm_copy_is_none_without_ffmpeg(db, monkeypatch):
    monkeypatch.setattr(photos.shutil, "which", lambda _n: None)
    assert photos.llm_jpeg(photos.save(db, JPEG, "image/jpeg", kind="inbox")) is None


# ── Task 2: coach tools ─────────────────────────────────────────────────────────────────────────────────────

from datetime import timedelta  # noqa: E402

from test_coach_tools import _live  # noqa: E402
from test_days import world  # noqa: E402, F401 (fixture)

from fitos.coach import tools  # noqa: E402
from fitos.core.timeutil import local_today  # noqa: E402

MEAL = {"day": None, "score": 7, "label": "almuerzo", "dish": "Arroz con pollo", "kcal": 700, "protein_g": 45,
        "carbs_g": 80, "fat_g": 20, "good": "Proteína.", "improve": "Más verdura."}


def test_meal_estimate_files_writes_and_counts(db):
    ph = photos.save(db, JPEG, "image/jpeg", kind="inbox")
    out = tools.run(db, "set_meal_estimate", {**MEAL, "photo_id": ph.id})
    assert ph.kind == "meal" and photos.meal_card(ph.analysis).kcal == 700
    assert out["day"] == local_today().isoformat() and out["analysis"] == ph.analysis
    assert out["day_totals"]["kcal"] == 700 and out["day_totals"]["meals"] == 1
    again = tools.run(db, "set_meal_estimate", {**MEAL, "photo_id": ph.id, "kcal": 900})  # a correction
    assert again["day_totals"]["kcal"] == 900 and again["day_totals"]["meals"] == 1


def test_meal_estimate_can_move_to_yesterday(db):
    ph = photos.save(db, JPEG, "image/jpeg", kind="inbox")
    yday = local_today() - timedelta(days=1)
    out = tools.run(db, "set_meal_estimate", {**MEAL, "photo_id": ph.id, "day": yday.isoformat()})
    assert ph.taken_on == yday and out["day"] == yday.isoformat() and out["day_totals"]["kcal"] == 700


@pytest.mark.parametrize("bad", [{"kcal": -1}, {"kcal": 9000}, {"protein_g": 900}, {"score": 11},
                                 {"photo_id": 999}, {"day": "tomorrow"}, {"day": "long-ago"}, {"dish": "x" * 400}])
def test_meal_estimate_refuses_bad_values(db, bad):
    ph = photos.save(db, JPEG, "image/jpeg", kind="inbox")
    when = {"tomorrow": local_today() + timedelta(days=1), "long-ago": local_today() - timedelta(days=8)}
    if bad.get("day") in when:
        bad = {"day": when[bad["day"]].isoformat()}
    with pytest.raises(tools.ToolError):
        tools.run(db, "set_meal_estimate", {**MEAL, "photo_id": ph.id, **bad})
    assert ph.kind == "inbox" and ph.analysis is None


def test_file_photo_and_get_meals(db):
    body_ph = photos.save(db, JPEG, "image/jpeg", kind="inbox")
    meal_ph = photos.save(db, JPEG, "image/jpeg", kind="inbox")
    tools.run(db, "file_photo", {"photo_id": body_ph.id, "kind": "body", "pose": "front", "note": None})
    assert (body_ph.kind, body_ph.pose) == ("body", "front")
    tools.run(db, "set_meal_estimate", {**MEAL, "photo_id": meal_ph.id})
    out = tools.run(db, "get_meals", {"day": None})
    assert [m["photo_id"] for m in out["meals"]] == [meal_ph.id] and out["day_totals"]["kcal"] == 700
    with pytest.raises(tools.ToolError):
        tools.run(db, "file_photo", {"photo_id": meal_ph.id, "kind": "selfie", "pose": None, "note": None})


def test_add_exercise_takes_a_target_weight(world, db):  # noqa: F811
    plan, _ws = _live(db)
    out = tools.run(db, "add_exercise", {"exercise_id": "crunch", "weight_kg": 40})
    added = [i for i in plan.items if i.exercise_id == "crunch"][0]
    assert added.target_weight_kg == 40 and "40" in out["summary"]
    for bad in (0, 600):
        with pytest.raises(tools.ToolError):
            tools.run(db, "add_exercise", {"exercise_id": "db_curl", "weight_kg": bad})
