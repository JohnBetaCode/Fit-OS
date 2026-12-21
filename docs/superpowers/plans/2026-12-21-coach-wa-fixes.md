# WhatsApp coach fixes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The WhatsApp coach understands what was done in a live session, logs it without friction, confirms changes reliably with one "sí", and finds exercises from loose Spanish/English words.

**Architecture:** Five independent fixes in existing modules: a ranked fallback search in `catalog/service.py`; a cardio rule in `training/assist.py` + `week.py`; log tools that auto-add and fall back to today's closed workout (`coach/tools.py`, `training/service.py`); a parser-miss hand-off in `wa/session_flow.py`; and pending changes that accumulate with a code-written line (`coach/pending.py`, `coach/agent.py`, `coach/prompts.py`).

**Tech Stack:** Python 3.12, SQLAlchemy 2, pytest (async tests), FakeLLM / FakeWaha doubles.

**Spec:** `docs/superpowers/specs/2026-12-21-coach-wa-fixes-design.md`

## Global Constraints

- Strict tool schemas stay ≤ `STRICT_SCHEMA_BUDGET` (3300 chars) and ≤ 15 union-typed params (tests exist); new params are tried against the live API from the server before deploying.
- Coach threads are append-only: the pending line goes only into the text sent out, never into stored assistant content.
- Every new user-visible string goes through `_()` with an English entry in `i18n/en_chat.py` (`test_i18n.py`).
- No real data in tests; test zone "America/Panama". Commits straight to `main`, English messages, no attribution lines.
- `make test` and `make lint` green before each commit.

## Review Focus

- A "sí" long after the proposal, with other messages in between: applies only what the last coach reply listed (the line is the guard) — Task 5 test `test_pending_line_lists_every_pending_change`.
- Logging twice to an exercise that wasn't in the plan adds it once — Task 3 `test_log_twice_adds_the_exercise_once`.
- Cardio logged after the workout closed, for an exercise not in the plan — Task 3 `test_log_cardio_after_the_workout_closed`.
- A query of only stop words or punctuation doesn't crash or return the whole catalog — Task 1 `test_loose_search_ignores_empty_queries`.
- Replies with content after the yes stay with the coach ("sí, el primero", "si pero con 40") — Task 5 `test_classify_tolerant`.

---

### Task 1: Loose bilingual exercise search for the coach

**Files:**
- Modify: `app/fitos/catalog/service.py` (after `search`)
- Modify: `app/fitos/coach/tools.py:160-162` (`_ex_brief`), `:227-236` (`search_exercises`)
- Test: `app/tests/test_coach_wa_fixes.py` (new)

**Interfaces:**
- Produces: `search_loose(db: Session, q: str, muscle: str | None = None, profile_tags: Iterable[str] | None = None, limit: int = 10) -> list[Exercise]`; `_ex_brief` adds `name_es`, `name_en`.

- [ ] **Step 1: Write the failing tests** (catalog from `make_catalog`, plus exercises made in the test with `make_exercise(db, id, name=...)`; set `name_es`/`name_en` explicitly):

```python
def test_loose_search_finds_mixed_words(world, db):
    make_exercise(db, "cable_curl", name="Cable Curl", muscle="biceps", tag="cable").name_es = "Curl de bíceps en polea"
    make_exercise(db, "one_arm_pd", name="Cable One Arm Tricep Pushdown", muscle="triceps", tag="cable")
    db.flush()
    assert search_loose(db, "curl bajo polea")[0].id == "cable_curl"
    assert search_loose(db, "single arm triceps pushdown")[0].id == "one_arm_pd"
    assert search_loose(db, "Curl de bíceps en polea")[0].id == "cable_curl"   # exact search still first

def test_loose_search_ignores_empty_queries(world, db):
    assert search_loose(db, "de la en") == [] and search_loose(db, " ¿? ") == []

def test_coach_search_returns_both_names(world, db):
    out = tools.run(db, "search_exercises", {"query": "curl bajo polea"})
    assert {"name_es", "name_en"} <= set(out[0])
```

- [ ] **Step 2: Run** `cd app && pytest -q tests/test_coach_wa_fixes.py -k search` → FAIL (`search_loose` missing).
- [ ] **Step 3: Implement `search_loose`.** Run `search(db, q=q, muscle=..., profile_tags=..., limit=limit)` first; if it returns rows, return them. Otherwise: tokens = folded words of `q` (lowercase, accents removed, `[a-z0-9]+`), minus stop words (`de del la el los las en con a al y para por un una the with on of an to`); none left → `[]`. Each token expands through `SYNONYMS` (dict token → tuple of alternatives, both directions; at least: polea/cable/pulley, mancuerna(s)/dumbbell, barra/barbell, maquina/machine/lever, banco/bench, single/un brazo/one arm, eliptica/elliptical, cinta/treadmill, escaladora/stepmill, bici/bicicleta/bike/cycle, remo/row, jalon/pulldown, sentadilla/squat, zancada/lunge, gemelos/pantorrilla/calf, hombro/shoulder, pecho/chest, espalda/back, bajo/low, alto/high, sentado/seated, inclinado/incline, declinado/decline, martillo/hammer, cuerda/rope, rusa/kettlebell, v/vgrip/v bar). Candidates = `search(db, q=None, muscle=..., profile_tags=..., limit=5000)`; score = tokens with any alternative inside the folded `name_es + " " + name_en`; keep score ≥ 1; order by score desc, staple first, shorter name; first `limit`.
- [ ] **Step 4:** `_ex_brief` adds `"name_es": ex.name_es, "name_en": ex.name_en`; `search_exercises` calls `search_loose`. The `muscle` filter stays.
- [ ] **Step 5: Run** the tests → PASS; `make test` green.
- [ ] **Step 6: Commit** `feat(coach): exercise search ranks loose Spanish/English words when the exact search finds nothing`.

### Task 2: Cardio added during a workout is timed

**Files:**
- Modify: `app/fitos/training/assist.py:307-335` (`add`), `app/fitos/training/week.py:172-192` (`add_item`)
- Modify: `app/fitos/coach/tools.py:101-105` (schema), `:511-522` (`add_exercise`), `summarize` text for minutes
- Test: `app/tests/test_coach_wa_fixes.py`

**Interfaces:**
- Produces: `assist.add(db, plan, exercise_id=None, group=None, rng=None, minutes: int | None = None) -> PlannedItem`; `week.add_item(db, plan, exercise_id, sets=3, minutes: int | None = None)`. Cardio = `load_kind == "duration" and movement_pattern == "cardio"`; item `sets=1, rep_min=rep_max=1`, `slot["duration_min"] = [minutes, minutes]` if given, else `[20, 25]`.

- [ ] **Step 1: Failing tests:**

```python
def _elliptical(db):
    ex = make_exercise(db, "elliptical", name="Walk Elliptical Cross Trainer", muscle="quads", pattern="cardio",
                       tag="machine", load_kind="duration")
    ex.name_es = "Elíptica"
    db.flush()
    return ex

def test_cardio_added_mid_workout_is_timed(world, db):
    _elliptical(db)
    plan, ws = _live(db)
    item = assist.add(db, plan, exercise_id="elliptical")
    assert (item.sets, item.slot["duration_min"]) == (1, [20, 25]) and cards.is_timed(item)

def test_add_exercise_takes_minutes_for_cardio(world, db):
    _elliptical(db)
    plan, ws = _live(db)
    out = tools.run(db, "add_exercise", {"exercise_id": "elliptical", "weight_kg": 0, "minutes": 15})
    item = db.get(PlannedItem, out["planned_item_id"])
    assert item.slot["duration_min"] == [15, 15] and "15 min" in out["summary"]
```

- [ ] **Step 2: Run** → FAIL (3 × reps item; unknown `minutes`).
- [ ] **Step 3: Implement.** Schema gains `"minutes": {"type": "number", "description": "cardio: minutos; 0 = 20–25"}`; handler validates `0 ≤ minutes ≤ 300`, `0`/missing → None, and refuses minutes on a non-cardio exercise (`ToolError`). `summarize` for `add_exercise` names the minutes when given.
- [ ] **Step 4: Run** the tests plus `test_strict_tool_schemas_stay_under_the_grammar_budget` and the union-limit test → PASS; `make test` green.
- [ ] **Step 5: Commit** `fix(coach): cardio added mid-workout is one timed item; add_exercise takes minutes`.

### Task 3: Logging what was done never needs a confirmation

**Files:**
- Modify: `app/fitos/training/service.py:382-388` (`_check_set`), `:468-488` (`add_set`), add `today_session`
- Modify: `app/fitos/coach/tools.py:304-324` (`log_set`), `:432-437` (`_live_item_for`), `:461-473` (`log_cardio`); tool descriptions say the exercise is added if missing
- Modify: `app/tests/test_coach_tools.py:139-145` (the bb_squat case now logs)
- Test: `app/tests/test_coach_wa_fixes.py`

**Interfaces:**
- Produces: `today_session(db) -> WorkoutSession | None` (the active session, else the latest workout dated `local_today()`); `add_set(db, ws, exercise_id, reps: int | None, weight_kg, rir, actor="user", duration_s: int | None = None)` (a set needs reps 1–100 or duration 1–18000 s).

- [ ] **Step 1: Failing tests:**

```python
def test_log_set_adds_a_missing_exercise(world, db):
    plan, ws = _live(db)
    tools.run(db, "log_set", {"sets": [{"reps": 8, "weight_kg": 50, "rir": 2}], "exercise_id": "bb_squat"})
    assert [s.exercise_id for s in ws.sets] == ["bb_squat"] and "bb_squat" in [i.exercise_id for i in plan.items]

def test_log_twice_adds_the_exercise_once(world, db):
    plan, ws = _live(db)
    for _ in range(2):
        tools.run(db, "log_set", {"sets": [{"reps": 8, "weight_kg": 50, "rir": 2}], "exercise_id": "bb_squat"})
    assert [i.exercise_id for i in plan.items].count("bb_squat") == 1 and len(ws.sets) == 2

def test_log_cardio_adds_the_machine(world, db):
    _elliptical(db)
    plan, ws = _live(db)
    tools.run(db, "log_cardio", {"minutes": 20, "exercise_id": "elliptical"})
    assert [(s.exercise_id, s.duration_s) for s in ws.sets] == [("elliptical", 1200)]

def test_log_cardio_after_the_workout_closed(world, db):
    _elliptical(db)
    plan, ws = _live(db)
    tr.finish_session(db, ws)
    tools.run(db, "log_cardio", {"minutes": 20, "exercise_id": "elliptical"})
    tools.run(db, "log_set", {"sets": [{"reps": 10, "weight_kg": 24, "rir": 1}], "exercise_id": "db_curl"})
    assert ws.state == "completed" and {(s.exercise_id, s.duration_s or s.reps) for s in ws.sets} >= \
        {("elliptical", 1200), ("db_curl", 10)}

def test_add_set_puts_a_missing_exercise_in_the_plan(world, db):
    # found 2026-12-21: sets added to a closed workout for an exercise outside the plan had no planned item, so
    # after reopening the workout they vanished from the live view and its totals
    plan, ws = _live(db)
    tr.finish_session(db, ws)
    st = tr.add_set(db, ws, "bb_squat", 8, 50.0, 2)
    item = db.get(PlannedItem, st.planned_item_id)
    assert item.exercise_id == "bb_squat" and item.status == "done"

def test_log_without_any_workout_today_still_refuses(world, db):
    with pytest.raises(tools.ToolError):
        tools.run(db, "log_set", {"sets": [{"reps": 8, "weight_kg": 50}], "exercise_id": "bb_squat"})
```

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.** `add_set`: an exercise with no item in `ws.planned` gets one appended to that plan
  (same fields as `assist.add`'s live item, cardio timed, `status="done"`, without the editable/live checks, since
  the workout may be closed), so every set has a planned item. Live session: a missing `exercise_id` goes through `assist.add(db, ws.planned, exercise_id=...)` (Task 2's cardio rule makes cardio timed), then logs as today. No live session but `today_session` returns a closed workout: `log_set` appends each entry with `tr.add_set(..., actor=ACTOR.get())`, `log_cardio` with `tr.add_set(db, ws, id, None, None, None, actor=..., duration_s=int(minutes * 60))`; without `exercise_id` there → `ToolError("di qué ejercicio")`. No workout today → `ToolError` as today. Update the bb_squat assertion in `test_coach_tools.py` to the new behavior.
- [ ] **Step 4: Run** → PASS; `make test` green.
- [ ] **Step 5: Commit** `fix(coach): logging what was done adds a missing exercise and works after the workout closed`.

### Task 4: Text the set parser can't read goes to the coach

**Files:**
- Modify: `app/fitos/wa/session_flow.py:603-605`
- Test: `app/tests/test_coach_wa_fixes.py`

**Interfaces:** none new; uses `fitos.coach.llm.available()`.

- [ ] **Step 1: Failing tests** (`fake_llm` fixture like `test_coach_pending.py`; a live session started with `_live`):

```python
async def test_unread_text_in_a_session_goes_to_the_coach(world, fake_llm, fake_wa):
    with session_scope() as db:
        _live(db)
    fake_llm.script = [llm_mod.fake_message([llm_mod.fake_text("Anotado: elíptica 20 min.")])]
    assert await sf.handle_text(0, "Hice elliptical 20min") == "coach"

async def test_unread_text_with_the_coach_off_gets_the_examples(world, fake_wa):
    with session_scope() as db:
        _live(db)
    assert await sf.handle_text(0, "Hice elliptical 20min") == "parse_fail"
```

- [ ] **Step 2: Run** → first FAIL (`parse_fail`).
- [ ] **Step 3: Implement:** before the canned reply, `if llm_mod.available(): return "coach"`.
- [ ] **Step 4: Run** → PASS; `make test` green.
- [ ] **Step 5: Commit** `fix(wa): in a workout, text the set parser can't read goes to the coach`.

### Task 5: Pending changes add up, one "sí" applies them, and the coach knows what happened

**Files:**
- Modify: `app/fitos/coach/pending.py` (whole module: `YES`, `NO`, `TAIL`, `classify`, `add`, `answer`, `confirm`; add `calls`, `pending_line`, `take_outcome`)
- Modify: `app/fitos/coach/agent.py:99-125` (`_ficha`), `:128-155` (`_propose`), `coach_turn` return (append the line)
- Modify: `app/fitos/wa/session_flow.py:295-306`, `app/fitos/wa/router.py:239`, `app/fitos/web/routes_main.py:771-774` (no more `moved_on` on other messages)
- Modify: `app/fitos/coach/prompts.py` (es + en rules), `app/fitos/i18n/en_chat.py`
- Modify: `app/tests/test_coach_pending.py:145-153`, `app/tests/test_coach_images.py` (`test_a_picture_drops_a_stale_proposal` → keeps it)
- Docs: `docs/design.md` (coach confirmations section), `docs/usage.md` (coach section)
- Test: `app/tests/test_coach_wa_fixes.py`

**Interfaces:**
- Produces: `calls(db, channel) -> list[dict]` (all fresh pending calls); `pending_line(db, channel) -> str` ("" when none; `_("⏳ Pendiente: {items}. ¿Lo hago? (sí/no)")`); `take_outcome(db, channel) -> str | None` (one-time text for the card, e.g. `_("Tu última respuesta (sí) aplicó: {items}.")`, `(no) descartó`, `expiró`, `falló: {error}`). The pref keeps `{"channel", "created_at", "calls": [...], "last": {"said": "yes|no|expired|failed", "items": [...], "error": str|None}}`.

- [ ] **Step 1: Failing tests:**

```python
@pytest.mark.parametrize(("text", "said"), [
    ("Siiii hp", "yes"), ("daleee parce", "yes"), ("de una", "yes"), ("sisas", "yes"), ("nooo", "no"),
    ("sí, el primero", None), ("si pero con 40", None), ("no se", None)])
def test_classify_tolerant(text, said):
    assert pending.classify(text) == said

async def test_changes_add_up_across_turns_and_one_yes_applies_them(world, fake_llm, fake_wa):
    d1, d2 = local_today() + timedelta(days=2), local_today() + timedelta(days=3)
    _script(fake_llm, ("rest_day", {"date": d1.isoformat()}))
    await sf.handle_text(0, "descanso el " + d1.isoformat())
    _script(fake_llm, ("rest_day", {"date": d2.isoformat()}))
    await sf.handle_text(0, "y también el " + d2.isoformat())
    assert await sf.handle_text(0, "Siiii hp") == "coach_confirm"
    with session_scope() as db:
        assert {d1, d2} <= set(days.between(db, d1, d2))

async def test_pending_line_lists_every_pending_change(world, fake_llm, fake_wa):
    # two proposals in two turns → the second coach message sent ends with both summaries and "(sí/no)"

async def test_the_card_says_what_the_last_yes_applied(world, fake_llm, fake_wa):
    # propose, "sí", next coach turn: the system card holds "aplicó" + the summary; the turn after, it doesn't

async def test_another_message_keeps_the_proposal(world, fake_llm, fake_wa):   # replaces the "drops" test
```

  (The three bodies follow `test_coach_pending.py`'s `_script` / `_propose_rest` helpers: assert on `fake_wa.sent[-1].text` and on the `role: "system"` message in `fake_llm.calls[-1]["messages"]`.)
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.**
  - `classify`: per word, collapse repeated letters (`re.sub(r"(.)\1+", r"\1", w)`) before matching sets that are collapsed the same way; `YES` += sip, sisas, listo, obvio, hagale, venga, correcto, exacto, confirmado, yeah; "de una" counts as yes; `TAIL` += hp, parce, bro, man, pues, todo, todos, eso, una, de, listo.
  - `add`: append to a fresh proposal of the same channel whatever the turn, refreshing `created_at`; a stale or other-channel one is replaced. `calls()` replaces `turn_calls` in `_propose` (dry runs stack on every pending call).
  - `answer`/`confirm`/`cancel`/expiry store `last`; `take_outcome` returns its text once and clears it.
  - `_ficha`: `take_outcome` line first, then the pending list (existing line).
  - `coach_turn`: when `pending_line(db, channel)` is non-empty, append `"\n\n" + line` to the returned reply only (WA and web).
  - Remove the `moved_on` calls on other messages (session_flow, router media path, web route); keep `moved_on` defined for the RPE prompt (`finishing`).
  - Prompts (es + en): "Never say a change is done: the app applies it when the person says yes, and the context card tells you what was applied. Don't list pending changes; the app adds that line. Log what the person says they did with log_set / log_cardio (an exercise not in the plan is added on its own); cardio in minutes."
  - English entries for every new string.
- [ ] **Step 4: Run** the new tests and `tests/test_coach_pending.py tests/test_coach_images.py` → PASS; `make test`, `make lint` green.
- [ ] **Step 5: Docs:** design.md (pending rules: accumulate 30 min, code line, outcome in the card, tolerant yes), usage.md (one "sí" for everything listed; log what you did in plain words).
- [ ] **Step 6: Commit** `fix(coach): pending changes add up and one "sí" applies them; the coach learns what was applied; tolerant yes/no`.

### Task 6: Check against the live API, then deploy (needs the person's yes)

- [ ] **Step 1:** From the server, send the new `TOOLS` with a one-line message through `client.chat` (the snippet pattern in memory) → `end_turn`.
- [ ] **Step 2:** Ask before `make deploy`; after it, `ping` in the group is not needed: verify with a server snippet that `search_loose(db, "curl bajo polea")` returns a cable curl and the classify cases above.
