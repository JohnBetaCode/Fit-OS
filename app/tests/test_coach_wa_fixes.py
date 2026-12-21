"""What a real gym session in the WhatsApp group showed the coach getting wrong (2026-12-21): loose exercise
names, cardio as reps, logging what was done, text the set parser can't read, and confirmations."""

from __future__ import annotations

from factories import make_exercise
from test_coach_tools import _live  # noqa: F401
from test_days import world  # noqa: F401 (fixture)

from fitos.catalog.service import search_loose
from fitos.coach import tools

# ── search ──────────────────────────────────────────────────────────────────

def test_loose_search_finds_mixed_words(world, db):  # noqa: F811
    make_exercise(db, "cable_curl", name="Cable Curl", muscle="biceps", tag="cable").name_es = "Curl de bíceps en polea"
    make_exercise(db, "one_arm_pd", name="Cable One Arm Tricep Pushdown", muscle="triceps", tag="cable")
    db.flush()
    assert search_loose(db, "curl bajo polea")[0].id == "cable_curl"
    assert search_loose(db, "single arm triceps pushdown")[0].id == "one_arm_pd"
    assert search_loose(db, "Curl de bíceps en polea")[0].id == "cable_curl"  # the exact search still first


def test_loose_search_ignores_empty_queries(world, db):  # noqa: F811
    assert search_loose(db, "de la en") == [] and search_loose(db, " ¿? ") == []
    assert search_loose(db, "", muscle="biceps")  # no words at all: browsing by muscle still works


def test_coach_search_returns_both_names(world, db):  # noqa: F811
    out = tools.run(db, "search_exercises", {"query": "curl bajo polea"})
    assert out and {"name_es", "name_en"} <= set(out[0])
