# Nutrition Tab Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Nutrition tab with macro targets computed from the person's data, today's intake from meal photos, the last 7 days, and the meal cards (moved from Progress).

**Architecture:** The coach's per-photo analysis text stays the source of truth; `photos.meal_card` also parses carbs and fat. A new `fitos/body/nutrition.py` holds the pure target math plus DB readers; a new `web/routes_nutrition.py` renders `nutrition.html`, which reuses the meal cards through a partial.

**Tech Stack:** FastAPI, Jinja2, SQLAlchemy 2, Tailwind v4 classes already in `base.html`, pytest.

**Spec:** `docs/superpowers/specs/2026-12-10-nutrition-tab-design.md`

## Global Constraints

- Every user-visible string goes through `_("Spanish text")` with its English entry in `app/fitos/i18n/en_web.py` (`test_i18n.py` fails otherwise).
- Docs, comments and commits in English; ruff line length 110; commits straight to `main`.
- No real person's data in code, tests or docs (synthetic values only).
- Targets: goal kcal factor fat_loss 0.80, recomp 1.00, health 1.00, strength 1.05, hypertrophy 1.10; protein g/kg fat_loss 2.2, recomp 2.0, hypertrophy 1.8, strength 1.8, health 1.4; fat 0.9 g/kg but ≥ 20% of kcal; carbs = remaining kcal / 4 (≥ 0); 4 meals per day; kcal rounded to 50, grams to 5.
- TDEE: mean wearable `day_kcal` over the 14 days before `on` (today excluded) when ≥ 5 days; else BMR × activity (scale `bmr_kcal`, else Mifflin–St Jeor); activity ≤ 2 days 1.375, 3–4 days 1.55, ≥ 5 days 1.725.
- A day is complete with ≥ 3 meals that have a kcal estimate; averages use complete days only.

## Review Focus

- A person with no wearable and no height/birth date: the page still renders, says how to get targets, and shows meals.
- A meal whose analysis is free text (no "Estimado" line) or has no analysis: counted as a meal without numbers, never crashes the sums.
- English estimate lines ("carbs ~45 g · fat ~38 g") parse like Spanish ones.
- Today's partial wearable `day_kcal` must not drag the TDEE down.
- Moving a photo or deleting it from the Nutrition page lands back on `/nutricion#comidas`, not on Progress.

---

### Task 1: Meal parser reads carbs and fat

**Files:**
- Modify: `app/fitos/body/photos.py` (regexes near `_KCAL`/`_PROTEIN`, `MealCard`, `meal_card`)
- Test: `app/tests/test_photos_measures.py`

**Interfaces:**
- Produces: `MealCard.carbs_g: int | None`, `MealCard.fat_g: int | None` (first match each, like `kcal`/`protein_g`).

- [ ] **Step 1: Write the failing test** `test_meal_card_reads_carbs_and_fat`:
```python
card = photos.meal_card(ANALYSIS)  # "carbohidrato ~30 g · grasa ~45 g"
assert (card.kcal, card.protein_g, card.carbs_g, card.fat_g) == (650, 32, 30, 45)
eng = photos.meal_card("Score: 8/10 · lunch\nEstimate: ~800 kcal · protein ~55 g · carbs ~70 g · fat ~20 g")
assert (eng.carbs_g, eng.fat_g) == (70, 20)
plural = photos.meal_card("Estimado: ~500 kcal · carbohidratos ~60 g · grasas ~10 g")
assert (plural.carbs_g, plural.fat_g) == (60, 10)
assert photos.meal_card("~70 g proteína, ~900 kcal").carbs_g is None
```
- [ ] **Step 2:** `cd app && . .venv/bin/activate && pytest tests/test_photos_measures.py::test_meal_card_reads_carbs_and_fat -q` → FAIL (`AttributeError: carbs_g`).
- [ ] **Step 3:** Add `_CARBS` (`carbohidratos?|carbohydrates?|carbs?`) and `_FAT` (`grasas?|fat`) regexes in the `~?\s*(\d+)\s*g` shape of `_PROTEIN`; add the two fields; fill them in `meal_card`.
- [ ] **Step 4:** Same pytest → PASS; `pytest tests/test_photos_measures.py -q` → all pass.
- [ ] **Step 5:** `git commit -m "feat(photos): meal cards read carbs and fat from the estimate"`

### Task 2: Nutrition service (targets and daily intake)

**Files:**
- Create: `app/fitos/body/nutrition.py`
- Test: `app/tests/test_nutrition.py`

**Interfaces:**
- Consumes: `photos.meal_card` (Task 1), `readiness.source(db)`, `readiness.rows_between(db, src, start, end)`, `body.latest_metric(db, kind)`, `body.get_profile(db)`, `body.age(prof, on)`.
- Produces:
  - `compute_targets(weight_kg: float, goal: str, tdee: float) -> dict[str, int]` with keys `kcal, protein_g, carbs_g, fat_g, protein_per_meal_g` (unknown goal → recomp factors).
  - `mifflin_bmr(weight_kg: float, height_cm: float, age: int, sex: str) -> float` (male +5, otherwise −161).
  - `activity_factor(days_per_week: int) -> float`.
  - `estimate_tdee(db, on: date) -> tuple[float, str, int] | None` → `(kcal, source, days)`, source one of `"wearable"`, `"scale_bmr"`, `"formula"`; `days` = wearable days used (0 otherwise).
  - `@dataclass Targets`: `kcal, protein_g, carbs_g, fat_g, protein_per_meal_g: int; tdee: int; tdee_source: str; tdee_days: int; weight_kg: float; weight_on: date; goal: str`.
  - `targets(db, on: date) -> Targets | None` (None without a body weight or without any TDEE).
  - `@dataclass DayIntake`: `day: date; meals: int; kcal: int; protein_g: int; carbs_g: int; fat_g: int; complete: bool`.
  - `days(db, start: date, end: date) -> list[DayIntake]` — every day in range, newest first, zeros when empty.
  - `week(db, on: date) -> dict` with `days` (7 `DayIntake`, ending `on`), `complete` (int), `avg` (`DayIntake | None`, mean of complete days, `day=on`, `meals` = mean rounded), `protein_per_meal` (`float | None`, mean protein over meals that have one).
  - Constants `MEALS_PER_DAY = 4`, `COMPLETE_MEALS = 3`, `TDEE_DAYS = 14`, `TDEE_MIN_DAYS = 5`.

- [ ] **Step 1: Write the failing tests** in `test_nutrition.py`:
```python
def test_targets_by_goal():
    assert nutrition.compute_targets(80, "recomp", 2400) == {
        "kcal": 2400, "protein_g": 160, "carbs_g": 280, "fat_g": 70, "protein_per_meal_g": 40}
    assert nutrition.compute_targets(80, "fat_loss", 2400) == {
        "kcal": 1900, "protein_g": 175, "carbs_g": 140, "fat_g": 70, "protein_per_meal_g": 45}
    # fat never below 20% of kcal
    assert nutrition.compute_targets(50, "hypertrophy", 3000)["fat_g"] == 75

def test_bmr_and_activity():
    assert nutrition.mifflin_bmr(80, 180, 30, "male") == 1780
    assert nutrition.mifflin_bmr(60, 165, 30, "female") == pytest.approx(1320.25)
    assert [nutrition.activity_factor(d) for d in (2, 4, 6)] == [1.375, 1.55, 1.725]

def test_tdee_prefers_the_wearable_and_skips_today(db): ...
    # make_profile(weight via BodyMetric weight_kg 80); wearable source rows day_kcal 2000,2100,...,2500 on the
    # 6 days before `on` and 600 on `on` → estimate_tdee == (2250.0, "wearable", 6)
def test_tdee_falls_back_to_scale_bmr_then_formula(db): ...
    # 4 wearable days only + bmr_kcal 1800 (source "renpho"), days_per_week 4 → (2790.0, "scale_bmr", 0)
    # no bmr, height 180, birth_date 30 years before, male, weight 80 → (1780*1.55, "formula", 0)
    # no height → None, and targets(db, on) is None
def test_days_sum_meals_and_mark_complete(db): ...
    # 3 meal photos on day D with estimates (500/30/50/20, 700/40/60/25, free text "rico") and 1 on D-1:
    # days(db, D-1, D) → [DayIntake(D, meals=3, kcal=1200, protein_g=70, carbs_g=110, fat_g=45, complete=False), ...]
    # (only 2 have kcal → not complete); add a 4th with kcal → complete=True; body photos are ignored
def test_week_averages_only_complete_days(db): ...
    # one complete day (3 meals, 2400 kcal) + one 1-meal day → week["complete"] == 1, avg.kcal == 2400,
    # protein_per_meal is the mean over all 4 meals with protein
```
Use the wearable source the way `test_whoop.py`/`test_rest.py` set it up (find the helper they use to make a source active), and `photos.save(db, JPEG, "image/jpeg", taken_on=..., kind="meal")` + `photos.update(..., analysis=...)` for meals.
- [ ] **Step 2:** `pytest tests/test_nutrition.py -q` → FAIL (module missing).
- [ ] **Step 3:** Implement `nutrition.py`. Raw values first, round at the end: `kcal_raw = tdee × factor`; `protein_raw = g/kg × weight`; `fat_raw = max(0.9 × weight, 0.20 × kcal_raw / 9)`; `carbs_raw = max(kcal_raw − 4 × protein_raw − 9 × fat_raw, 0) / 4`; kcal → nearest 50, grams → nearest 5, `protein_per_meal_g` = `protein_raw / MEALS_PER_DAY` → nearest 5. Module docstring cites the spec.
- [ ] **Step 4:** `pytest tests/test_nutrition.py -q` → PASS.
- [ ] **Step 5:** `git commit -m "feat(body): nutrition targets from TDEE and goal, daily intake from meal photos"`

### Task 3: Nutrition tab (page, nav, meals moved, docs)

**Files:**
- Create: `app/fitos/web/routes_nutrition.py`, `app/fitos/web/templates/nutrition.html`, `app/fitos/web/templates/_meals.html`
- Modify: `app/fitos/main.py` (include router), `app/fitos/web/ui.py` (`tab_labels`, `TAB_HREFS` after progreso, `TAB_ICONS["nutricion"] = "🥗"`, `MORE_KEYS`), `app/fitos/web/templates/progress.html` (meals section → link card), `app/fitos/web/routes_main.py` (`_meal_days` moves to `routes_nutrition.py`; photo routes' meal redirects), `app/fitos/wa/router.py` (meal link), `app/fitos/i18n/en_web.py`, `docs/usage.md`, `docs/design.md`
- Test: `app/tests/test_nutrition.py`, `app/tests/test_photos_measures.py`

**Interfaces:**
- Consumes: `nutrition.targets`, `nutrition.days`, `nutrition.week`, `Targets`, `DayIntake` (Task 2); `MealCard.carbs_g/fat_g` (Task 1).
- Produces: `GET /nutricion` (tab key `nutricion`), section ids `metas`, `hoy`, `semana`, `comidas`; meal redirects to `/nutricion#comidas`.

- [ ] **Step 1: Write the failing tests:**
  - `test_nutrition_page_shows_targets_today_and_meals` (in `test_nutrition.py`): profile recomp + weight 80 + 6 wearable days at 2400 → `GET /nutricion` 200; `'id="metas"'`, `"2400 kcal"`, `"160 g"`, `'id="hoy"'`, `'id="comidas"'` and a meal card (`class="meal-card`) present; the "where it comes from" line mentions the wearable days.
  - `test_nutrition_page_without_data_explains_how` : no weight → 200, text `"Registra tu peso"` and no `id="metas"` numbers; meals still listed.
  - `test_nutrition_tab_in_nav_and_more`: `/` HTML has `href="/nutricion"`; `/mas` lists it.
  - In `test_photos_measures.py`: `test_meals_show_as_cards_with_score` and the `id="comidas"` assertions now read `/nutricion`; the body-timeline test slices `/progreso` by `id="fotos"` to the meals link card instead of `id="comidas"`; a meal uploaded, moved (`/tipo`) or deleted from the meals page redirects (303) to `/nutricion#comidas`, a body photo still to `/progreso#fotos`.
  - WA: the "Comida guardada" message links `/nutricion#comidas` (extend the existing WA meal test at line ~73).
- [ ] **Step 2:** `pytest tests/test_nutrition.py tests/test_photos_measures.py -q` → the new/changed tests FAIL.
- [ ] **Step 3:** Implement:
  - `routes_nutrition.py`: `GET /nutricion` renders `nutrition.html` with tab `"nutricion"` and `targets`, `today` (`days(db, today, today)[0]`), `week`, `meal_days` (the moved `_meal_days`), `today` date.
  - `_meals.html`: the meals `<section id="comidas">` (with `score_badge` macro) moved verbatim from `progress.html`, plus a meal-only upload form (`kind=meal` hidden) and the card line showing carbs/fat when present.
  - `nutrition.html` sections in order: **Metas** (4 tiles kcal/P/C/F + protein per meal; one source line: wearable "gasto promedio de tu reloj ({n} días)", scale "metabolismo basal de la báscula × actividad", formula "fórmula con peso, estatura y edad × actividad"; plus weight and goal); **Hoy** (4 bars intake vs target, "{n} comidas registradas", an "incompleto" chip when not complete); **Últimos 7 días** (table day · meals · kcal · P · C · F, incomplete rows muted; footer with the complete-days average and "proteína por comida: X g de Y g"; when `complete == 0` say "Manda al menos 3 comidas en un día para ver promedios"); then `{% include "_meals.html" %}`. No targets → one card "Registra tu peso (y conecta un reloj o completa estatura y fecha de nacimiento) para calcular tus metas."
  - `progress.html`: replace the meals section with a small card linking `/nutricion#comidas` ("🍽️ Tus comidas y macros están en Nutrición").
  - Photo routes: `_photo_anchor` callers redirect to `/nutricion#comidas` for meals and `/progreso#fotos` for body photos.
  - WA link `/nutricion#comidas` for meals.
  - English entries for every new string; docs: usage tab table gets a **Nutrition** (Nutrición) row and Progress loses meals; design tab list includes Nutrición.
- [ ] **Step 4:** `pytest -q` (whole suite) → all pass; `make lint` → clean.
- [ ] **Step 5:** `make dev`, open `/nutricion` with demo data, check the page on a narrow (mobile) and wide window; `make down`.
- [ ] **Step 6:** `git commit -m "feat(web): Nutrition tab with targets, today, last 7 days and the meals"`
