"""Training timelapse: one body-map frame per day, each muscle lit by that day's hard sets."""

from __future__ import annotations

import shutil
import stat
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
from factories import log_session, make_catalog

from fitos.cli import main
from fitos.core.timeutil import fmt_date
from fitos.training import timelapse
from fitos.web import bodymap

D = date(2026, 3, 10)


@pytest.fixture
def cat(db):
    return make_catalog(db)


def test_day_sets_weights_primary_and_secondary(db, cat):
    # 2 hard sets, 1 warm-up and 1 set at RIR 5 (not hard)
    log_session(db, D, "pushup", [(12, None, 2), (10, None, 2), (15, None, 5)], warmups=1)
    assert timelapse.day_sets(db, D, D) == {D: {"chest": 2.0, "triceps": 1.0}}
    assert timelapse.hard_set_counts(db, D, D) == {D: 2}


def test_day_sets_stays_in_range(db, cat):
    log_session(db, D + timedelta(days=1), "pushup", [(12, None, 2)])  # the next day
    log_session(db, D - timedelta(days=1), "pushup", [], warmups=2)  # only warm-ups
    assert timelapse.day_sets(db, D, D) == {}
    assert timelapse.day_sets(db, D - timedelta(days=1), D) == {}


@pytest.mark.parametrize(("sets", "lvl"), [(0, 0), (0.5, 1), (2, 1), (2.5, 2), (6, 3), (7.5, 4), (8, 5), (12, 5)])
def test_level_steps(sets, lvl):
    assert timelapse.level(sets) == lvl


def test_glow_starts_at_the_untrained_grey():
    assert len(timelapse.GLOW) == 6 and timelapse.GLOW[0] == bodymap.MAP_COLORS["none"]


def test_frame_has_the_date_and_the_brightest_step():
    svg = timelapse.frame_svg("male", D, {"chest": 9.0, "triceps": 4.5}, total=9)
    assert fmt_date(D) in svg and str(D.year) in svg and timelapse.GLOW[5] in svg
    assert "9 series duras" in svg  # sets done, not the weighted sum of muscles (13.5)
    rest = timelapse.frame_svg("male", D, {})
    body = rest.split("<text", 1)[0]  # the legend shows every step: look at the figures only
    assert not any(c in body for c in timelapse.GLOW[1:])


def test_standalone_svg_without_footer_is_unchanged():
    svg = bodymap.standalone_svg(bodymap.figures(None, {}, {}, {}))
    assert 'viewBox="0 0 1448 1448"' in svg and "<text" not in svg


needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def test_frames_one_per_day(db, cat):
    log_session(db, D, "pushup", [(12, None, 2)])
    log_session(db, D + timedelta(days=2), "pushup", [(12, None, 2)])
    assert len(timelapse.frames(db, D, D + timedelta(days=2))) == 3  # the rest day in between too
    svgs = timelapse.frames(db, None, D + timedelta(days=2))
    assert len(svgs) == 3 and fmt_date(D) in svgs[0]


def test_frames_refuses_bad_ranges(db, cat):
    with pytest.raises(ValueError):
        timelapse.frames(db, None, None)  # no workouts yet
    log_session(db, D, "pushup", [(12, None, 2)])
    with pytest.raises(ValueError):
        timelapse.frames(db, D, D - timedelta(days=1))
    with pytest.raises(ValueError):
        timelapse.frames(db, D, D + timedelta(days=timelapse.MAX_DAYS))  # 401 days


@needs_ffmpeg
def test_render_gif_writes_a_gif(tmp_path):
    out = timelapse.render_gif([timelapse.frame_svg(None, D, {"chest": 3})] * 2, tmp_path / "t.gif")
    assert out.read_bytes()[:6] == b"GIF89a"


def test_render_gif_leaves_nothing_on_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(timelapse.bodymap, "rasterize", lambda svg, out: False)
    with pytest.raises(RuntimeError):
        timelapse.render_gif([timelapse.frame_svg(None, D, {})], tmp_path / "t.gif")
    assert list(tmp_path.iterdir()) == []


@needs_ffmpeg
def test_cli_writes_the_file(tmp_path, db, cat):
    log_session(db, D, "pushup", [(12, None, 2)])
    db.commit()
    out = tmp_path / "x.gif"
    assert main(["timelapse", "--from", D.isoformat(), "--to", D.isoformat(), "--out", str(out)]) == 0
    assert out.read_bytes()[:6] == b"GIF89a" and stat.S_IMODE(out.stat().st_mode) == 0o600


def test_cli_explains_a_bad_range(tmp_path, capsys):
    out = tmp_path / "x.gif"
    assert main(["timelapse", "--out", str(out)]) == 1  # no workouts
    assert "timelapse:" in capsys.readouterr().err and not out.exists()


@needs_ffmpeg
def test_render_gif_memory_stays_bounded(tmp_path):
    # the container has 384 MB: a one-pass palettegen buffers every frame (about 300 MB at 120 frames).
    # Measured in a fresh process, so earlier tests' children don't count.
    one = tmp_path / "one.png"
    assert bodymap.rasterize(timelapse.frame_svg(None, D, {"chest": 3}), one)
    code = (
        "import resource, shutil, sys\n"
        "from pathlib import Path\n"
        "from fitos.training import timelapse\n"
        "one = Path(sys.argv[1])\n"
        "timelapse.bodymap.rasterize = lambda svg, out: shutil.copyfile(one, out) and True\n"
        "timelapse.render_gif(['x'] * 120, Path(sys.argv[2]))\n"
        "print(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)\n"
    )
    res = subprocess.run([sys.executable, "-c", code, str(one), str(tmp_path / "t.gif")], capture_output=True,
                         text=True, check=True, cwd=Path(timelapse.__file__).parents[2])
    assert int(res.stdout.split()[-1]) < 200_000  # KB
