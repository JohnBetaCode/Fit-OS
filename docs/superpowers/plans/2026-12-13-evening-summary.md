# Evening Summary Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A daily 19:30 WhatsApp message with the day's workout, food against targets, recovery, a short
comment (LLM when available, rules otherwise) and a recovery body-map image.

**Architecture:** A new scheduler job `evening_summary` calls `fitos/training/evening.py`, which gathers numbers
from existing services (session summary, nutrition, recovery, day marks), asks the coach LLM for a comment with a
deterministic fallback, rasterizes the body-map SVG with `ffmpeg` (librsvg) and enqueues an image through the
outbox.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy, pytest, ffmpeg (already in the image), Anthropic SDK via
`coach/llm.py`.

**Spec:** `docs/superpowers/specs/2026-12-13-evening-summary-design.md`

## Global Constraints
- No new Python dependencies; works on arm64 and amd64.
- Every user-visible string through `_()` with its English entry (`i18n/en_chat.py` for chat/job text,
  `i18n/en_web.py` for the settings label); `test_i18n.py` must pass.
- Background work runs inside `tenancy.as_user` (the scheduler already does this); never guess a user.
- The message never depends on the LLM; numbers come from code; the LLM only comments.
- Defaults: `evening_summary_enabled: True`, `evening_summary_hour: "19:30"`.
- Rule notes, at most 3, in this order: missing meal photos; protein < 80 % of target (≥ 3 meals); kcal more
  than 15 % off target (≥ 3 meals); workout longer than 1.5 × `session_minutes`; sleep or energy ≤ 2 in the
  day's workout note.
- PNG at `tenancy.user_dir() / "reports" / f"evening-{date}.png"`; literal colors; no text in the image.
- Caption over 1000 characters → image with the short header as caption, then the full text as a text message.
- LLM: `parse` with `EveningComment(comment: str)`, effort `low`, 45 s timeout, purpose `evening_summary`.
- `make test` and `make lint` green; commits in English straight to `main`.

## Review Focus
1. A workout still active at 19:30 → reported as in progress, never as finished (test in Task 2).
2. Two completed sessions on the same day (cardio in the morning, weights later) → both summarized (Task 2).
3. A person without targets (no weight yet) or without any history → no crash; food line without targets,
   map all neutral/ready (Tasks 1, 2).
4. The LLM answers empty, whitespace or a wall of text → fallback to rules, or trimmed to 3 lines (Task 3).
5. A long day (many PRs and skipped items) pushes the caption past WhatsApp's limit → split send (Task 4).

---

### Task 1: Body-map image

**Files:**
- Modify: `app/fitos/web/bodymap.py`
- Test: `app/tests/test_evening.py` (new)

**Interfaces:**
- Consumes: `figures(sex, fills, tips, rank) -> list[dict]` (existing; male/female front viewBox
  `0 0 724 1448`, back `724 0 724 1448`: one shared coordinate space).
- Produces:
  - `MAP_COLORS: dict[str, str]` = `{"ready": "#3ddc97", "recovering": "#f5b942", "fatigued": "#ff6b6b",
    "none": "#4a525e", "sil": "#3b424d", "bg": "#0b1220", "stroke": "#080d16"}`
  - `standalone_svg(figs: list[dict], width: int = 900) -> str` — one `<svg>` with `viewBox="0 0 1448 1448"`,
    `width`/`height` attributes, a `bg` rect, every part's paths filled with its literal `fill` (or `none`
    color; silhouette parts with `sil`), muscle strokes `stroke` width 3. No `var(`, no `<text>`.
  - `rasterize(svg: str, out: Path, timeout_s: float = 30.0) -> bool` — writes `out` (parents created) with
    `ffmpeg -v error -y -f svg_pipe -i - -frames:v 1 <out>` (svg on stdin); False if ffmpeg is missing
    (`shutil.which`), exits non-zero, times out, or the file is not a PNG.

- [ ] **Step 1: Write the failing tests**

```python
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
```

- [ ] **Step 2: Run** `cd app && . .venv/bin/activate && pytest tests/test_evening.py -q` — Expected: FAIL
  (ImportError: `MAP_COLORS`).
- [ ] **Step 3: Implement** `MAP_COLORS`, `standalone_svg`, `rasterize` in `bodymap.py` (subprocess.run with
  `input=svg.encode()`, `capture_output=True`, `timeout=timeout_s`; catch `OSError`/`TimeoutExpired`).
- [ ] **Step 4: Run** the same command — Expected: 3 passed.
- [ ] **Step 5: Commit** `feat(body): standalone body-map SVG and PNG rasterizing with ffmpeg`

### Task 2: Evening report, rule notes and text

**Files:**
- Create: `app/fitos/training/evening.py`
- Modify: `app/fitos/i18n/en_chat.py`
- Test: `app/tests/test_evening.py`

**Interfaces:**
- Consumes: `wa.session_flow._summary_text(db, ws) -> str` (lazy import, as `routes_train` does);
  `nutrition.days(db, on, on)[0] -> DayIntake`, `nutrition.targets(db, on) -> Targets | None`;
  `recovery.recovery(db) -> list[MuscleRecovery]`; `days.between(db, on, on)`, `days.label(kind)`;
  `assist.parse_note(notes) -> (sleep, energy, text)`; `get_profile(db).session_minutes`;
  `catalog.service.muscle_label(key)`.
- Produces:
  - `evening_report(db, on: date) -> dict` with keys `date`, `workouts: list[str]` (one `_summary_text` per
    completed session that day, oldest first), `active: bool` (a session of that day still active),
    `marked: str | None` (day label), `intake: DayIntake`, `targets: Targets | None`,
    `recovery: dict[str, list[str]]` (`fatigued`/`recovering`/`ready` → muscle labels, most fatigued first),
    `session_min: int` (sum of completed sessions' minutes), `planned_min: int | None`,
    `sleep: int | None`, `energy: int | None` (from the latest completed session's note).
  - `rule_notes(r: dict) -> list[str]` (≤ 3, order from Global Constraints).
  - `report_text(r: dict, comment: list[str]) -> str`.
  - `HEADER = "🌙 *Balance del día*"` (passed through `_()` where used).

Text layout (Spanish source; each line `_()`):
```
🌙 *Balance del día* · 13/12
<each workout summary>            | ⏳ Entreno en curso | 🤒 Día marcado: <label> | 😴 Día de descanso
🍽️ 1730 / 2250 kcal · P 120/165 · C 155/235 · G 68/75 g · 3 comidas   (no targets: no "/target"; no meals: 🍽️ Sin fotos de comida hoy)
🔴 Fatigado: … / 🟠 Recuperando: … / 🟢 Listo: …   (a line only when its list is non-empty)
💬 <comment line>                  (one per line, at most 3)
```

- [ ] **Step 1: Write the failing tests** (synthetic data; reuse `_meal`/`_est` style from `test_nutrition.py`,
  `log_session` from `factories.py`)

```python
def test_report_with_workout_and_meals(world):  # completed session today + 3 meal photos + weight
    with session_scope() as db:
        r = evening_report(db, TODAY)
        text = report_text(r, [])
    assert len(r["workouts"]) == 1 and not r["active"] and r["intake"].meals == 3
    assert text.startswith("🌙 *Balance del día*") and "Sesión cerrada" in text and "3 comidas" in text
    assert "🔴 Fatigado:" in text or "🟠 Recuperando:" in text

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
    assert r["active"] and r["workouts"] == [] and "⏳ Entreno en curso" in report_text(r, [])

def test_two_sessions_same_day(world_two):
    with session_scope() as db:
        assert len(evening_report(db, TODAY)["workouts"]) == 2

def test_rule_notes_order_and_cap():
    r = {"intake": DayIntake(TODAY, 3, 1500, 90, 150, 50, True), "targets": TARGETS_2250_165,
         "session_min": 130, "planned_min": 60, "sleep": 2, "energy": 3, "workouts": ["x"], "active": False}
    notes = rule_notes(r)
    assert len(notes) == 3 and "proteína" in notes[0].lower() and "kcal" in notes[1] and "min" in notes[2]
    r["intake"] = DayIntake(TODAY, 1, 600, 40, 60, 20, False)
    assert "fotos" in rule_notes(r)[0]
```

- [ ] **Step 2: Run** `pytest tests/test_evening.py -q` — Expected: FAIL (no module `fitos.training.evening`).
- [ ] **Step 3: Implement** `evening_report`, `rule_notes`, `report_text` and add every new Spanish string to
  `en_chat.py` (section `# ── training/evening.py`).
- [ ] **Step 4: Run** `pytest tests/test_evening.py tests/test_i18n.py -q` — Expected: all pass.
- [ ] **Step 5: Commit** `feat(training): evening report, rule-based notes and summary text`

### Task 3: Coach comment with fallback

**Files:**
- Modify: `app/fitos/training/evening.py`
- Test: `app/tests/test_evening.py`

**Interfaces:**
- Consumes: `coach.llm` (`available()`, `get_llm().parse(purpose, output_format, model=, effort=,
  max_tokens=, messages=)`, `config()["model"]`), `i18n.lang()`.
- Produces:
  - `class EveningComment(BaseModel): comment: str`
  - `EVENING_PROMPTS: dict[str, str]` (`"es"`, `"en"`; `{report}` placeholder; asks for 2–3 short, frank lines
    about the numbers given, no new numbers, no greeting).
  - `async coach_comment(report_text: str, timeout_s: float = 45.0) -> list[str] | None` — None when the LLM is
    unavailable, raises, times out, refuses, or returns no non-blank line; else ≤ 3 stripped non-blank lines,
    each cut to 200 chars.

- [ ] **Step 1: Write the failing tests**

```python
async def test_comment_none_without_llm():
    assert await coach_comment("x") is None  # LLM_MODE=off in tests

async def test_comment_from_llm(fake_llm):
    fake_llm.script.append(SimpleNamespace(stop_reason="end_turn", usage=None,
                                           parsed_output=EveningComment(comment="Uno\n\nDos\nTres\nCuatro")))
    assert await coach_comment("x") == ["Uno", "Dos", "Tres"]
    assert fake_llm.calls[-1]["purpose"] == "evening_summary"

async def test_comment_falls_back_on_bad_answers(fake_llm):
    fake_llm.script.append(SimpleNamespace(stop_reason="end_turn", usage=None, parsed_output=EveningComment(comment="  ")))
    assert await coach_comment("x") is None
    fake_llm.script.append(SimpleNamespace(stop_reason="refusal", usage=None, parsed_output=None))
    assert await coach_comment("x") is None
```
(`fake_llm` fixture as in `test_coach_pending.py`: `llm_mode="fake"`, `set_llm(FakeLLM())`.)

- [ ] **Step 2: Run** `pytest tests/test_evening.py -q` — Expected: FAIL (ImportError `coach_comment`).
- [ ] **Step 3: Implement** with `asyncio.wait_for`, catching `Exception` (log warning) like `adjust_plan`.
- [ ] **Step 4: Run** — Expected: pass.
- [ ] **Step 5: Commit** `feat(coach): LLM comment for the evening summary with a deterministic fallback`

### Task 4: The job, settings and docs

**Files:**
- Modify: `app/fitos/training/evening.py`, `app/fitos/jobs.py`, `app/fitos/scheduler.py`,
  `app/fitos/core/prefs.py`, `app/fitos/web/routes_main.py`, `app/fitos/web/templates/settings.html`,
  `app/fitos/i18n/en_chat.py`, `app/fitos/i18n/en_web.py`, docs that list the scheduled messages
  (`README.md`, `docs/design.md`/`docs/architecture.md` where the morning plan and Sunday summary are listed).
- Test: `app/tests/test_evening.py`, `app/tests/test_scheduler.py`

**Interfaces:**
- Consumes: Tasks 1–3; `outbox.gym_chat()`, `enqueue_media(db, "image", path, caption, handler=)`,
  `enqueue_text(db, text, handler=)`; `prefs.get`; `local_now()`; `tenancy.user_dir()`.
- Produces:
  - `async send_evening_summary(now: datetime | None = None) -> str` — returns `_("sin grupo configurado")`,
    `_("fuera de ventana (el proceso arrancó tarde)")` (more than 3 h after `evening_summary_hour`),
    `_("enviado")` or `_("enviado sin imagen")`. Builds the report inside one `session_scope`, calls
    `coach_comment` outside it (fallback `rule_notes`), rasterizes the recovery map
    (`MAP_COLORS[status]` per muscle, `figures(get_profile(db).sex, …)`), enqueues with `handler="evening"`.
  - `Job("evening_summary", "daily", time_pref="evening_summary_hour", enabled_pref="evening_summary_enabled")`
    and `@job_handler("evening_summary")` in `jobs.py`.
  - Prefs defaults `evening_summary_enabled: True`, `evening_summary_hour: "19:30"`; settings checkbox
    `_("Balance del día por la noche a las")` + time input; saved by `/ajustes`.

- [ ] **Step 1: Write the failing tests**

```python
async def test_job_sends_image_with_caption(world, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    monkeypatch.setattr(evening, "rasterize", lambda svg, out, **k: out.parent.mkdir(parents=True, exist_ok=True) or out.write_bytes(PNG) or True)
    assert await send_evening_summary(AT_1930) == "enviado"
    with session_scope() as db:
        msg = db.scalars(select(WaMessage).where(WaMessage.handler == "evening")).one()
    assert msg.kind == "image" and msg.body.startswith("🌙") and "💬" in msg.body

async def test_job_text_only_when_image_fails(world, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    monkeypatch.setattr(evening, "rasterize", lambda *a, **k: False)
    assert await send_evening_summary(AT_1930) == "enviado sin imagen"  # one text message, handler "evening"

async def test_job_window_and_long_caption(world, tmp_path, monkeypatch):
    assert await send_evening_summary(AT_1930 + timedelta(hours=4)) == "fuera de ventana (el proceso arrancó tarde)"
    monkeypatch.setattr(evening, "report_text", lambda r, c: "🌙 " + "x" * 1200)
    # image (short caption) + a separate text with the full balance
```
In `test_scheduler.py`: `due_jobs` at 19:31 with defaults includes `("evening_summary", day)`; with
`evening_summary_enabled=False` it does not. Settings: POST `/ajustes` with `evening_summary_hour=20:00` and no
checkbox persists `"20:00"` and `False`.

- [ ] **Step 2: Run** `pytest tests/test_evening.py tests/test_scheduler.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement** the job, registration, prefs, settings form/route, i18n entries, docs lines.
- [ ] **Step 4: Run** `make test && make lint` — Expected: all pass, ruff clean.
- [ ] **Step 5: Commit** `feat(wa): daily evening summary with workout, food, recovery map and coach comment`
