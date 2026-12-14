"""Evening summary: the day's workout, food and recovery in one WhatsApp message with a body-map picture.
All values are synthetic."""

from __future__ import annotations

import shutil

import pytest

from fitos.web.bodymap import MAP_COLORS, figures, rasterize, standalone_svg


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
