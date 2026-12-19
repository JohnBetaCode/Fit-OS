"""Training timelapse: one body-map frame per day, each muscle lit by that day's hard sets."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from factories import log_session, make_catalog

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
