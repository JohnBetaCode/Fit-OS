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
