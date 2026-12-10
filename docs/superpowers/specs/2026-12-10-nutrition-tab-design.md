# Nutrition tab — short design

Status: approved in chat (2026-12-10). Small change: this doc records what was agreed plus the builder's calls.

## Intent

The person sends meal photos; the coach writes an estimate per photo ("Estimado: ~650 kcal · proteína ~32 g ·
carbohidrato ~45 g · grasa ~38 g"). Today only kcal and protein are read, per meal, inside Progress. They want one
place to see **what their daily macros should be** and **what they are eating**, estimated from the meals they
send, so they can see the gap (usually protein) at a glance.

## Goals

- A **Nutrition** tab (`/nutricion`) with:
  1. **Targets** computed from their own data (kcal, protein, carbs, fat, protein per meal), each with a one-line
     "where this comes from".
  2. **Today**: the sum of today's meals against the targets, as bars, with how many meals were logged.
  3. **Last 7 days**: one row per day (meals, kcal, P, C, F), the average of *complete* days and the average
     protein per meal against the per-meal target.
  4. **Meals**: the meal cards move here from Progress (Progress keeps a link).
- The meal parser also reads carbs and fat (Spanish and English).

## Non-goals (this round)

- A food database, barcode scanning or itemised food logging.
- Manually overriding the targets (later: prefs that win over the computed values).
- A daily macro line in WhatsApp; exposing targets to the coach tools.
- Editing an estimate from the UI (the coach writes it with `fitos photos set --analysis`).

## Anti-goals

- Showing a day with one logged meal as if it were the day's intake: incomplete days are marked and left out of
  the averages.
- Any real person's data in code, tests, fixtures or docs (the repo is public).

## Approaches

- **A. Parse the analysis text at read time (chosen).** The analysis text is already the source of truth and
  `meal_card` already parses it; add carbs/fat. No migration, no backfill; a few meals per day is cheap to parse.
  Trade-off: depends on the estimate line keeping its shape (covered by tests; free text still shows).
- B. Structured macro columns on `progress_photos`, filled when the analysis is saved. Sturdier queries, but a
  migration and a backfill for the same numbers the text already holds.
- C. An itemised food log (foods × grams). Much more precise and much more work for the person; out of scope.

## Targets (numbers come from code)

- **Energy expenditure (TDEE)**: mean of the wearable's `day_kcal` over the last 14 days *before today* (today is
  partial), when there are ≥ 5 such days. Otherwise BMR × activity factor: BMR from the scale's latest `bmr_kcal`,
  else Mifflin–St Jeor (weight, height, age, sex); factor from `days_per_week` (≤ 2: 1.375, 3–4: 1.55, ≥ 5: 1.725).
- **kcal** = TDEE × goal factor: fat_loss 0.80, recomp 1.00, health 1.00, strength 1.05, hypertrophy 1.10.
- **Protein** = g/kg of latest body weight: fat_loss 2.2, recomp 2.0, hypertrophy 1.8, strength 1.8, health 1.4.
- **Fat** = 0.9 g/kg, but at least 20% of kcal.
- **Carbs** = the remaining kcal / 4 (never below 0).
- **Protein per meal** = protein / 4 meals.
- Rounding: kcal to 50, grams to 5. No body weight → no targets, with a hint to log weight.

## Builder's calls

- Service in `fitos/body/nutrition.py`: a pure `compute_targets(...)` plus DB readers (`targets(db, on)`,
  `days(db, start, end)`), so the math is unit-tested without a database.
- A day is **complete** with ≥ 3 meals that have a kcal estimate.
- Tab key `nutricion`, label "Nutrición" / "Nutrition", icon 🥗, after Progress in the desktop bar and in the
  mobile "More" list (the bottom bar stays at five).
- Meal uploads, "it's a body photo" and delete from the Nutrition page return to `/nutricion#comidas`; the
  WhatsApp "meal saved" link points to `/nutricion#comidas`.
- Docs: usage (tab table), design (tab list), this spec.
