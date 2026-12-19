# Images to the WhatsApp Coach Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every picture sent to the WhatsApp group goes to the coach (unless captioned as progress), which files
it, estimates meals in the format Nutrition reads, acts on instructions, or asks.

**Architecture:** The router saves an incoming picture as an unfiled photo (kind `inbox`) and runs one coach turn
whose user message carries an image *reference*; `_history` expands references to base64 from a JPEG copy made
once per photo, so resends are identical. New tools let the coach file photos, write meal estimates (formatted by
code) and read the day's meals; `add_exercise` takes a target weight. Coach unavailable or failed → today's
caption rules.

**Tech Stack:** Python 3.12, SQLAlchemy 2, FastAPI, Anthropic tool use (image blocks), ffmpeg, pytest.

**Spec:** `docs/superpowers/specs/2026-12-19-coach-images-design.md`

## Global Constraints
- Images to Claude: base64 JPEG, long edge ≤ 1568 px, made once per photo with ffmpeg and stored next to the
  photo (mode 0600); every resend byte-identical.
- Stays local (never sent): a caption containing `progreso`/`progress`, made only of pose words, or exactly a
  `PHOTO_WORDS` entry. Everything else goes to the coach while `llm.available()`.
- Coach unavailable, a failed call, or a refusal → today's caption rules, unchanged.
- At most 20 strict tools (`test_strict_tools_stay_within_the_api_limit`); log/change tools are strict.
- Every user-visible string through `_()` with its English entry (`i18n/en_chat.py` for chat/coach text,
  `en_core.py` for body/photos text — follow where neighbouring strings live); `test_i18n.py` must pass.
- Plans/photos are health data: tests use synthetic bytes only. Ruff at 110. Commits in English, no attribution.

## Review Focus
1. The coach call fails on a captionless physique picture → it is filed as a progress photo (today's rule) and
   the person gets the failure message; nothing stays `inbox` silently.
2. "progreso semana 3" and "frente" stay local (the LLM is never called); "máquina de espalda 40 kg" and
   "foto de esta máquina" go to the coach.
3. A second coach turn the same day resends the earlier image with the same bytes.
4. ffmpeg missing, a HEIC picture, or a photo deleted after its turn → a fixed text block in its place; the turn
   still runs.
5. `set_meal_estimate` with out-of-range numbers, an unknown photo id or a future day → a tool error, the photo
   unchanged.

---

### Task 1: Photos — the `inbox` kind, the LLM copy, the estimate formatter, the local rule

**Files:**
- Modify: `app/fitos/body/photos.py`, `app/fitos/cli_domain.py` (`photos list --kind` choices),
  `app/fitos/i18n/en_core.py` (or wherever photos strings live)
- Test: `app/tests/test_coach_images.py` (new)

**Interfaces:**
- Produces: `photos.KINDS == ("body", "meal", "inbox")`; `photos.stays_local(words: str) -> bool` (`words` is
  the normalized caption, as `norm()` gives it); `photos.llm_jpeg(ph: ProgressPhoto) -> bytes | None`;
  `photos.format_estimate(*, score: float, label: str, dish: str, kcal: int, protein_g: int, carbs_g: int,
  fat_g: int, good: str, improve: str) -> str`. `photos.delete` also removes the LLM copy.

- [ ] **Step 1: Write the failing tests**

```python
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
    assert text.splitlines()[0] == "Nota: 7/10 · almuerzo"        # English: "Score: 7/10 · lunch" etc.

def test_inbox_photos_stay_out_of_the_galleries(db):
    ph = photos.save(db, JPEG, "image/jpeg", source="wa", kind="inbox")
    assert photos.by_date(db, "body") == [] and photos.by_date(db, "meal") == []
    photos.update(db, ph, kind="meal")
    assert photos.by_date(db, "meal")[0][1] == [ph]

@needs_ffmpeg
def test_llm_copy_is_a_small_jpeg_made_once(db):
    ph = photos.save(db, _png(3000, 2000), "image/png", kind="inbox")      # synthetic, via ffmpeg lavfi
    a, b = photos.llm_jpeg(ph), photos.llm_jpeg(ph)
    assert a == b and a[:3] == b"\xff\xd8\xff" and max(_size(a)) <= 1568
    photos.delete(db, ph)
    assert not any(photos.photos_dir().rglob("*.llm.jpg"))

def test_llm_copy_is_none_without_ffmpeg(db, monkeypatch):
    monkeypatch.setattr(photos.shutil, "which", lambda _n: None)
    assert photos.llm_jpeg(photos.save(db, JPEG, "image/jpeg", kind="inbox")) is None
```

- [ ] **Step 2: Run and watch them fail** — `cd app && . .venv/bin/activate && pytest -q tests/test_coach_images.py`
  → `AttributeError: module 'fitos.body.photos' has no attribute 'stays_local'`.

- [ ] **Step 3: Implement** in `photos.py`: `"inbox"` in `KINDS`; `stays_local` per the Global Constraints
  (import `PHOTO_WORDS` by moving it from `wa/router.py` into `photos.py` and importing it back in the router);
  `llm_jpeg` writes `<original stem>.llm.jpg` beside the original with
  `ffmpeg -i <src> -vf "scale='min(1568,iw)':'min(1568,ih)':force_original_aspect_ratio=decrease" -q:v 3`, mode
  0600, and returns its bytes (None when ffmpeg is missing, the original is gone, or ffmpeg fails);
  `format_estimate` builds the five lines with `_()` keys `"Nota: {score}/10 · {label}"`, `"Plato: {dish}"`,
  `"Estimado: ~{kcal} kcal · proteína ~{protein} g · carbohidrato ~{carbs} g · grasa ~{fat} g."`,
  `"Bien: {text}"`, `"Mejora: {text}"` (English: `Score:`, `Dish:`, `Estimate: ~… kcal · protein ~… g · carbs ~… g
  · fat ~… g.`, `Good:`, `Improve:`); a whole score prints without decimals. `photos list --kind` accepts
  `inbox`.

- [ ] **Step 4: Run green** — `pytest -q tests/test_coach_images.py tests/test_photos_measures.py` → all pass.

- [ ] **Step 5: Commit** `feat(photos): inbox kind, a JPEG copy for Claude and the meal estimate format`.

---

### Task 2: Coach tools for photos and meals

**Files:**
- Modify: `app/fitos/coach/tools.py`, `app/fitos/i18n/en_chat.py`
- Test: `app/tests/test_coach_images.py`

**Interfaces:**
- Consumes: Task 1 (`format_estimate`, `KINDS`); `nutrition.days(db, d, d)[0]` (`DayIntake`) and
  `nutrition.targets(db, d)` (`Targets | None`).
- Produces tools (names, schema, kind):
  - `file_photo {photo_id: int, kind: "meal"|"body"|"inbox", pose: "front"|"side"|"back"|null, note: str|null}`
    — log → `{"ok", "photo_id", "kind"}`.
  - `set_meal_estimate {photo_id: int, day: "YYYY-MM-DD"|null, score: number, label: str, dish: str, kcal: int,
    protein_g: int, carbs_g: int, fat_g: int, good: str, improve: str}` — log → `{"ok", "photo_id", "day",
    "analysis", "day_totals": {meals, kcal, protein_g, carbs_g, fat_g}, "targets": {kcal, protein_g, carbs_g,
    fat_g} | None}`. Files the photo as a meal; `day` (null = its `taken_on`) moves `taken_on`.
  - `get_meals {day: "YYYY-MM-DD"|null}` — read → `{"day", "meals": [{photo_id, time, analysis}], "day_totals",
    "targets"}`.
  - `add_exercise {exercise_id: str, weight_kg: number|null}` — the new plan item's `target_weight_kg`.

- [ ] **Step 1: Write the failing tests**

```python
def test_meal_estimate_files_writes_and_counts(db, world):
    ph = photos.save(db, JPEG, "image/jpeg", kind="inbox")
    out = tools.run(db, "set_meal_estimate", {"photo_id": ph.id, "day": None, "score": 7, "label": "almuerzo",
        "dish": "Arroz con pollo", "kcal": 700, "protein_g": 45, "carbs_g": 80, "fat_g": 20,
        "good": "Proteína.", "improve": "Más verdura."})
    assert ph.kind == "meal" and photos.meal_card(ph.analysis).kcal == 700
    assert out["day_totals"]["kcal"] == 700 and out["day_totals"]["meals"] == 1

def test_meal_estimate_can_move_to_yesterday(db, world): ...   # day=yesterday → taken_on, totals of that day

@pytest.mark.parametrize("bad", [{"kcal": -1}, {"kcal": 9000}, {"protein_g": 900}, {"score": 11},
                                 {"photo_id": 999}, {"day": "<tomorrow>"}])
def test_meal_estimate_refuses_bad_values(db, world, bad):
    # ToolError, and the photo's kind and analysis are unchanged

def test_file_photo_and_get_meals(db, world): ...   # body + pose "front"; get_meals lists only meals of the day

def test_add_exercise_takes_a_target_weight(db, world): ...   # weight_kg 40 → item.target_weight_kg == 40;
                                                              # 0 or 600 → ToolError
```

- [ ] **Step 2: Run and watch them fail** → `ToolError: tool desconocida: set_meal_estimate`.

- [ ] **Step 3: Implement** the three handlers, the `weight_kg` argument (validated 0 < w ≤ 500, set after
  `assist.add`), the schemas (strict through the existing loop: all keys required, optional ones nullable),
  `KINDS` (`file_photo`/`set_meal_estimate` log, `get_meals` read), `summarize` lines for proposals
  (`add_exercise` names the weight when given), and descriptions that say when to use each (food → estimate
  unless told otherwise; body → file as body; corrections → `get_meals` then `set_meal_estimate` again).
  Limits: score 0–10, kcal 0–5000, each macro 0–500 g, text fields ≤ 300 chars, day not in the future and at
  most 7 days back.

- [ ] **Step 4: Run green** — `pytest -q tests/test_coach_images.py tests/test_coach_tools.py` → all pass
  (including `test_strict_tools_stay_within_the_api_limit`: 14 strict).

- [ ] **Step 5: Commit** `feat(coach): tools to file photos, estimate meals and read the day's meals`.

---

### Task 3: A coach turn that sees a picture

**Files:**
- Modify: `app/fitos/coach/agent.py`, `app/fitos/coach/prompts.py`, `app/fitos/i18n/en_chat.py`
- Test: `app/tests/test_coach_images.py`

**Interfaces:**
- Consumes: Task 1 (`llm_jpeg`), Task 2 (tool names in the prompt).
- Produces: `async coach_turn(text: str, channel: str = "wa", thread_id: int | None = None,
  photo_ids: list[int] | None = None) -> tuple[str | None, bool]` → `(reply, failed)`; `None, False` when the
  coach is unavailable; a refusal or an exception → `(message, True)`. `coach_reply(...)` keeps its signature
  and returns `coach_turn(...)[0]`. Stored user content: per photo `{"type": "image", "source": {"type":
  "fitos_photo", "photo_id": N}}`, then `{"type": "text", "text": _("[foto #{id}] {caption}")}` (no caption →
  `_("[foto #{id}] (sin texto)")`); `visible_text` = `"📷 " + caption` (or `"📷"`).

- [ ] **Step 1: Write the failing tests**

```python
async def test_the_coach_sees_the_picture(world, fake_llm, db_photo):
    reply, failed = await agent.coach_turn("", photo_ids=[db_photo.id])
    sent = fake_llm.calls[-1]["messages"]
    img = next(b for m in sent if m["role"] == "user" for b in m["content"] if b.get("type") == "image")
    assert img["source"]["type"] == "base64" and img["source"]["media_type"] == "image/jpeg"
    assert f"#{db_photo.id}" in json.dumps(sent) and not failed

async def test_a_later_turn_resends_the_same_bytes(world, fake_llm, db_photo): ...   # second coach_turn("¿y?")
    # the image block in call 2 == the one in call 1

async def test_a_missing_picture_becomes_text(world, fake_llm, db_photo, monkeypatch): ...
    # llm_jpeg → None: no image block, a text block "(no pude abrir la imagen #N)"; deleted photo: "(imagen #N borrada)"

async def test_a_failed_call_is_reported(world, fake_llm, db_photo, monkeypatch): ...
    # chat raises → (failure message, True); the thread still satisfies the system-message rule
```
  (`db_photo`: an `inbox` photo saved from synthetic JPEG bytes, with `llm_jpeg` monkeypatched to return fixed
  bytes when ffmpeg is absent.)

- [ ] **Step 2: Run and watch them fail** → `AttributeError: module 'fitos.coach.agent' has no attribute
  'coach_turn'`.

- [ ] **Step 3: Implement**: `coach_turn` (the body of today's `coach_reply`, plus the photo blocks and the
  failed flag); `_history` expands `fitos_photo` references with `photos.llm_jpeg` (missing row →
  `_("(imagen #{id} borrada)")`, no bytes → `_("(no pude abrir la imagen #{id})")`); an "Imágenes / Pictures"
  section in both system prompts: food → `set_meal_estimate` unless the person says otherwise, then answer with
  the estimate and the day's totals from the tool; a body picture → `file_photo` body; a machine with an
  instruction → `search_exercises` then `add_exercise` (with `weight_kg`), closest match or ask when not found;
  unclear → say what you see and ask; corrections → `get_meals` then `set_meal_estimate`; never estimate food the
  person says isn't theirs; never show photo ids.

- [ ] **Step 4: Run green** — `pytest -q tests/test_coach_images.py tests/test_coach_and_pages.py` → all pass.

- [ ] **Step 5: Commit** `feat(coach): a turn can carry pictures, resent identically`.

---

### Task 4: WhatsApp pictures go to the coach

**Files:**
- Modify: `app/fitos/wa/router.py` (`handle_media`), `docs/usage.md` (photos), `README.md` (coach line)
- Test: `app/tests/test_coach_images.py`

**Interfaces:**
- Consumes: `photos.stays_local`, `photos.save(..., kind="inbox")`, `agent.coach_turn` (Tasks 1, 3);
  `llm.available()`.

- [ ] **Step 1: Write the failing tests** (WhatsApp messages as in `test_photos_measures.py`: `_incoming`,
  `fake_wa.files`, `outbox.drain_once`; the coach on via the `fake_llm` fixture shape)

```python
async def test_a_picture_goes_to_the_coach_and_becomes_a_meal(world, fake_wa, fake_llm):
    fake_llm.script = [fake_message([fake_tool_use("t1", "set_meal_estimate", {... "photo_id": 1 ...})]),
                       fake_message([fake_text("Arroz con pollo: ~700 kcal. Vas 700 de 2100.")])]
    # captionless picture → one coach call with an image block; photo 1 is a meal with an analysis;
    # the group gets the coach's text

async def test_progress_captions_never_reach_the_coach(world, fake_wa, fake_llm):
    # "progreso semana 3" and "frente" → saved as body photos, fake_llm.calls == []

async def test_a_failed_coach_files_by_caption(world, fake_wa, fake_llm, monkeypatch):
    # chat raises: "" → body photo + the failure text; "almuerzo" → meal; "que es esto" → deleted + today's
    # "Guardo fotos de progreso…" message; no photo left as inbox

async def test_coach_off_keeps_todays_rules(world, fake_wa):   # test_photo_over_whatsapp stays green unchanged
```

- [ ] **Step 2: Run and watch them fail** → the picture is saved as `body` and `fake_llm.calls == []`.

- [ ] **Step 3: Implement** in `handle_media`: compute `words`; if `photos.stays_local(words)` or not
  `llm.available()` → today's code, unchanged. Otherwise the same download/validation (same messages), save as
  `inbox` with `note=caption or None`, `reply, failed = await coach_turn(caption, channel="wa",
  photo_ids=[ph.id])`, enqueue `reply` (handler `"coach"`). When `failed` or `reply is None`, and the photo is
  still `inbox`: apply today's caption rule (meal word → meal; no caption → body with its pose; anything else →
  delete the photo and send today's "Guardo fotos…" message), plus today's confirmation text for a filed photo.
  Docs: `docs/usage.md` photos paragraph (any picture goes to the coach while it is on; captions that keep a
  picture local; off → as before) and the README coach line.

- [ ] **Step 4: Run the whole suite and lint** — `make test`, `make lint` → all pass, `All checks passed!`

- [ ] **Step 5: Commit** `feat(wa): pictures in the group go to the coach`.
