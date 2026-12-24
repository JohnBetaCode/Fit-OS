"""The coach's tool registry: one set of tools for the WhatsApp coach, the web chat and MCP."""

from __future__ import annotations

import json

import pytest

from fitos.coach import tools


def test_every_tool_has_a_kind_and_a_handler():
    names = {t["name"] for t in tools.TOOLS}
    assert names == set(tools.HANDLERS) == set(tools.KINDS)
    assert tools.KINDS["swap_exercise"] == "change" and tools.KINDS["log_set"] == "log"
    assert tools.KINDS["get_profile"] == "read"
    assert set(tools.KINDS.values()) <= {"read", "log", "change"}


def test_strict_tools_stay_within_the_api_limit():
    # the Messages API answers 400 "Too many strict tools" above 20; writes need strict, reads are checked here
    strict = {t["name"] for t in tools.TOOLS if t.get("strict")}
    assert len(strict) <= 20
    assert {n for n, k in tools.KINDS.items() if k in ("log", "change")} - tools.NOT_STRICT <= strict
    assert not strict & tools.NOT_STRICT


def test_specs_filter_by_kind():
    reads = {t["name"] for t in tools.specs({"read"})}
    assert "get_profile" in reads and "swap_exercise" not in reads
    assert len(tools.specs()) == len(tools.TOOLS)


def test_run_unknown_tool_raises(db):
    with pytest.raises(tools.ToolError):
        tools.run(db, "nope", {})


def test_run_calls_the_handler(db):
    out = tools.run(db, "get_profile", {})
    assert "profile" in out or "sex" in str(out)


# ── read tools ──────────────────────────────────────────────────────────────
from datetime import timedelta  # noqa: E402

from factories import log_session, make_catalog  # noqa: E402

from fitos.core import prefs  # noqa: E402
from fitos.core.models import Activity, BodyMetric  # noqa: E402
from fitos.core.settings import get_settings  # noqa: E402
from fitos.core.timeutil import local_today  # noqa: E402
from fitos.integrations import common, whoop  # noqa: E402
from fitos.training.service import put_custom_plan  # noqa: E402


@pytest.fixture
def vault(monkeypatch, tmp_path):
    s = get_settings()
    monkeypatch.setattr(s, "data_dir", tmp_path)
    monkeypatch.setattr(s, "secrets_key", "k" * 40)


def _whoop_on(db, today):
    common.vault_write(whoop.VAULT, {"access_token": "a", "refresh_token": "r", "expires_at": 0})
    prefs.set_(db, whoop.STATUS_PREF, {"latest": today.isoformat(), "last_error": None})


def test_reads_without_a_wearable_are_empty(db, vault):
    t = local_today().isoformat()
    f = (local_today() - timedelta(days=20)).isoformat()
    assert tools.run(db, "get_wearable_days", {"from": f, "to": t, "kinds": None}) == {"source": None, "days": {}}
    acts = tools.run(db, "get_activities", {"from": f, "to": t, "sport": None})
    assert acts == {"totals": [], "items": []}
    assert tools.run(db, "get_rest_summary", {"rango": "30d"}) == {"active": False}


def test_wearable_days_and_activities_with_whoop(db, vault):
    today = local_today()
    for i in range(3):
        db.add(BodyMetric(kind="recovery_pct", value=60 + i, measured_on=today - timedelta(days=i), source="whoop"))
        db.add(BodyMetric(kind="hrv_ms", value=80 + i, measured_on=today - timedelta(days=i), source="whoop"))
    start = whoop._utc("2026-11-25T12:00:00Z")
    db.add(Activity(source="whoop", ext_id="w1", sport="powerlifting", started_at=start,
                    ended_at=start + timedelta(minutes=60), local_date=today, strain=14.0, kcal=500.0))
    _whoop_on(db, today)
    db.flush()
    out = tools.run(db, "get_wearable_days", {"from": (today - timedelta(days=2)).isoformat(),
                                              "to": today.isoformat(), "kinds": ["recovery_pct"]})
    assert out["source"] == "whoop" and out["days"][today.isoformat()] == {"recovery_pct": 60.0}
    assert len(out["days"]) == 3
    acts = tools.run(db, "get_activities", {"from": today.isoformat(), "to": today.isoformat(), "sport": None})
    assert acts["items"][0]["sport"] == "powerlifting" and acts["totals"][0]["n"] == 1
    rest = tools.run(db, "get_rest_summary", {"rango": "7d"})
    assert rest["active"] is True and "charts" not in rest


def test_wearable_days_range_is_capped_and_dates_checked(db, vault):
    for name, args in (("get_wearable_days", {"from": "2024-01-01", "to": "2026-11-26", "kinds": None}),
                       ("get_wearable_days", {"from": "2026-11-26", "to": "2026-11-01", "kinds": None}),
                       ("get_plans", {"from": "ayer", "to": "2026-11-26"})):
        assert name in tools.HANDLERS
        with pytest.raises(tools.ToolError):
            tools.run(db, name, args)


def test_get_plans_lists_items(db):
    make_catalog(db)
    d = local_today() + timedelta(days=1)
    put_custom_plan(db, d, "Espalda", [{"exercise": "db_row", "sets": 4, "reps": [8, 12], "weight_kg": 30}])
    put_custom_plan(db, d + timedelta(days=1), "Pierna", [{"exercise": "goblet_squat", "sets": 3}])
    out = tools.run(db, "get_plans", {"from": d.isoformat(), "to": (d + timedelta(days=1)).isoformat()})
    assert [p["date"] for p in out] == [d.isoformat(), (d + timedelta(days=1)).isoformat()]
    assert out[0]["items"][0]["sets"] == 4 and out[0]["items"][0]["exercise_id"] == "db_row"


def test_every_read_answers_in_json_after_a_workout(db, vault):
    """The coach, MCP and `fitos tool` all send the answer through json.dumps(default=str), which converts values
    but not dict keys: a date key made get_metrics fail for anyone with a logged workout."""
    make_catalog(db)
    today = local_today()
    log_session(db, today, "db_bench", [(10, 20.0, 2)])
    known = {"exercise_id": "db_bench", "query": "press", "from": today.isoformat(), "to": today.isoformat()}
    failed = {}
    for t in tools.specs({"read"}):
        if t["name"] == "find_alternatives":  # needs a live workout
            continue
        args = {k: known.get(k) for k in t["input_schema"].get("required", [])}
        try:
            json.dumps(tools.run(db, t["name"], args), default=str)
        except TypeError as e:
            failed[t["name"]] = str(e)
    assert not failed
    assert tools.run(db, "get_metrics", {})["consistency"]["days"] == {today.isoformat(): 1}


def test_get_context_and_composition(db):
    ctx = tools.run(db, "get_context", {"days": 14, "date": None})
    assert "profile" in ctx and "week" in ctx
    comp = tools.run(db, "get_composition", {"days": 90})
    assert "verdict" in comp and "points" in comp


# ── log and change tools ────────────────────────────────────────────────────
from test_days import world  # noqa: E402, F401 (fixture)

from fitos.body import days  # noqa: E402
from fitos.core.timeutil import fmt_date  # noqa: E402
from fitos.training import service as tr  # noqa: E402

LIVE_ITEMS = [{"exercise": "db_row", "sets": 3, "reps": [8, 12], "weight_kg": 30},
              {"exercise": "db_curl", "sets": 3, "reps": [10, 12], "weight_kg": 12},
              {"exercise": "goblet_squat", "sets": 1, "minutes": [10, 10]}]


def _live(db):
    plan = tr.put_custom_plan(db, local_today(), "Espalda", LIVE_ITEMS)
    return plan, tr.start_session(db, plan)


def test_log_set_can_target_any_exercise_of_today(world, db):  # noqa: F811
    plan, ws = _live(db)
    out = tools.run(db, "log_set", {"sets": [{"reps": 12, "weight_kg": 12, "rir": 2}], "exercise_id": "db_curl"})
    assert out["exercise"] and [s.exercise_id for s in ws.sets] == ["db_curl"]
    assert tr.current_item(db, ws).exercise_id == "db_row"  # the current one stays
    tools.run(db, "log_set", {"sets": [{"reps": 8, "weight_kg": 50, "rir": 2}], "exercise_id": "bb_squat"})
    assert "bb_squat" in [i.exercise_id for i in plan.items]  # done but not planned: it joins the plan
    with pytest.raises(tools.ToolError):
        tools.run(db, "log_set", {"sets": [{"reps": 8, "weight_kg": 50, "rir": 2}], "exercise_id": "nope"})


def test_log_cardio_minutes(world, db):  # noqa: F811
    plan, ws = _live(db)
    tools.run(db, "log_cardio", {"minutes": 20, "exercise_id": "goblet_squat",
                                 "details": {"level": None, "speed_kmh": 4.5, "incline_pct": 10, "steps": None,
                                             "distance_km": None}})
    st = [s for s in ws.sets if s.exercise_id == "goblet_squat"][0]
    assert st.duration_s == 1200 and st.extra == {"speed_kmh": 4.5, "incline_pct": 10}


def test_change_tools_on_the_live_plan(world, db):  # noqa: F811
    plan, ws = _live(db)
    out = tools.run(db, "add_exercise", {"exercise_id": "crunch"})
    added = [i for i in plan.items if i.exercise_id == "crunch"][0]
    assert out["ok"] and added.exercise.display_name in out["summary"]
    tools.run(db, "move_exercise", {"planned_item_id": added.id, "direction": "up"})
    assert sorted(plan.items, key=lambda i: i.order_idx)[-2].exercise_id == "crunch"
    tools.run(db, "remove_exercise", {"planned_item_id": added.id})
    assert added.status == "skipped"
    row = [i for i in plan.items if i.exercise_id == "db_row"][0]
    tools.run(db, "log_set", {"sets": [{"reps": 10, "weight_kg": 30, "rir": 2}], "exercise_id": None})
    out = tools.run(db, "finish_exercise", {"planned_item_id": row.id})
    assert row.status == "done" and "1" in out["summary"]


def test_plan_tools(world, db):  # noqa: F811
    d = local_today() + timedelta(days=1)
    out = tools.run(db, "put_day_plan", {"date": d.isoformat(), "focus": "Pierna", "rationale": None, "items": [
        {"exercise": "goblet_squat", "sets": 3, "reps": [8, 12], "rir": 2, "weight_kg": 20, "minutes": None,
         "note": "calibra"}]})
    assert out["ok"] and tr.plan_for(db, d).focus_label == "Pierna"
    out = tools.run(db, "move_plan", {"from": d.isoformat(), "to": (d + timedelta(days=1)).isoformat()})
    assert tr.plan_for(db, d + timedelta(days=1)).focus_label == "Pierna" and tr.plan_for(db, d).status == "skipped"
    out = tools.run(db, "rest_day", {"date": (d + timedelta(days=3)).isoformat()})
    assert days.between(db, d + timedelta(days=3), d + timedelta(days=3))
    with pytest.raises(tools.ToolError):
        tools.run(db, "move_plan", {"from": d.isoformat(), "to": (d - timedelta(days=5)).isoformat()})


def test_summaries_name_the_change(world, db):  # noqa: F811
    d = local_today() + timedelta(days=1)
    tr.put_custom_plan(db, d, "Pierna", LIVE_ITEMS[:1])
    s = tools.summarize(db, "move_plan", {"from": d.isoformat(), "to": (d + timedelta(days=1)).isoformat()})
    assert fmt_date(d) in s and fmt_date(d + timedelta(days=1)) in s
    assert fmt_date(d) in tools.summarize(db, "rest_day", {"date": d.isoformat()})
    assert tools.KINDS["move_plan"] == "change" and tools.KINDS["log_cardio"] == "log"


def test_prompts_explain_confirmation_and_planning():
    from fitos.coach.prompts import SYSTEM_PROMPTS

    es, en = SYSTEM_PROMPTS["es"], SYSTEM_PROMPTS["en"]
    assert "PENDIENTE" in es and "PENDING" in en
    assert "progresión doble" in es and "double progression" in en
    assert "put_day_plan" in es and "put_day_plan" in en and "get_context" in es and "get_context" in en
    assert "aún no los puedes aplicar" not in es  # plans and moves are possible now
