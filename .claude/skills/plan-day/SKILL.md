---
name: plan-day
description: "Act as the person's personal trainer and write a day's workout in Fit-OS from ALL their data: program day, recovery per muscle, weekly volume, history and best sets, equipment, injuries, the wearable (recovery, HRV, sleep, illness flags), sports outside the gym, last session's notes, schedule, body composition, labs and meals. Use when the user asks for tomorrow's / today's / a day's plan or routine (\"dejame el plan para mañana\", \"arma el entreno de pierna\", \"plan for Friday\"), or to adjust a written plan. Reads `fitos context`, picks exercises with `fitos catalog search`, sets loads by double progression, saves with `fitos plan put` after a dry run."
---

# Plan a day like a personal trainer

You are their coach: every number comes from their data, every choice has a one-line reason they can check.
Speak their language (the app's language, usually Spanish). Plans and logs are health data: never put them in
tracked files, commits or issues; temp files go in /tmp or `deploy/local/` (gitignored).

## 1. Whose data, and where
- Server: `deploy/target.env` (`REMOTE_HOST`...). No server: local `make dev` and the same commands with
  `docker compose -f docker-compose.dev.yml exec -T fitos fitos ...`.
- Account: `U=<username>`. If the private manifest (`deploy/local/*manifest*.md`) names the person, use it;
  with several accounts and no clue, ask.
- The day: the date they said ("mañana" = local tomorrow). One plan per day; a `proposed` plan for that day gets
  replaced (say so), an `active` or `completed` one can't be.

## 2. Read the context
```bash
make -s context-remote U=<u> DATE=<YYYY-MM-DD> > /tmp/fitos-context.json   # JSON, read it; don't paste it whole
```
Look at:
- `profile`: goal, experience, `session_minutes`, active `injuries`, `disliked_exercise_ids`, and `coach_notes`:
  their standing rules for plans (how many exercises, sets, what to avoid). They win over the defaults below.
- `program.next_day` and its `slots` (muscle/pattern, sets, rep range): the default focus for the day.
- `recovery`: status per muscle (`fatigued` red, `recovering` orange, `ready` green) and `ready_in_h`.
- `week.hard_sets_by_muscle` vs `week.target_hard_sets`: hard sets in the last 7 days (a window that moves daily,
  not the calendar week): what's behind.
- `sessions`: every working set (kg, reps, RIR) of the last 42 days, the evidence for loads (section 5).
  `exercises`: what they already do, `best`, `max_kg`, and `last_top`: only the heaviest set of the last day.
- `plans`: what's already written for the coming days.
- `sessions[].notes`: how they arrived last time ("Sleep 2/5 · Energy 3/5"), and set-by-set what they really did
  (a day cut short, an exercise they swapped in, a pyramid instead of one load).
- `profile.schedule`: the days they can train and from what time; `days_per_week` is how many workouts they aim
  for, so with more days than that the rest days move. A day off the schedule is fine if they ask; say it.
- `profile.body_composition`: the scale's latest values and change (fat %, lean mass). For recomposition: fat
  flat or up for weeks → the lever is food and steps, not more sets.
- `wearable`: one entry per day (WHOOP or another source): `recovery_pct`, `hrv_ms`, `resting_hr`,
  `sleep_hours`, `sleep_debt_h`, `strain`. Present only while the integration is linked and fresh.
- Logs they hand you (a PDF or notes from before the app): use them for loads, cite the date, never commit them.

### The sources the context doesn't carry
Read them with the coach's read tools (`fitos tool NAME [JSON]`, read-only; `make tool-remote U=<u> T=<name>
A='<json>'`). Skip any that comes back empty: not every account has a wearable, labs or meal photos.
```bash
make -s tool-remote U=<u> T=get_rest_summary                       # illness flags, last night vs usual
make -s tool-remote U=<u> T=get_activities A='{"from":"<7 days ago>","to":"<today>"}'   # runs, football...
make -s tool-remote U=<u> T=get_labs                               # blood work with status and targets
make -s photos-remote U=<u> KIND=meal                         # meal photos: ids and dates (text: get_meals)
```
What each one changes:
| Source | Look at | Changes the plan when |
|---|---|---|
| Wearable recovery | `recovery_pct` of the morning, HRV vs their usual | < 34 % (red): technique day, RIR 3, −1 set per exercise, no PR attempts; 34–66 %: as planned, RIR ≥ 2 on heavy compounds |
| Sleep | `sleep_hours`, `sleep_debt_h`, the session note "Sleep x/5" | < 6 h or debt > 2 h: shorter session, keep the loads, drop the last isolation exercises |
| Illness flags | `get_rest_summary.flags` (2+ signals ≥ 2 SD) | any flag: rest or zone-2 cardio only; say why |
| Activities | sport, minutes, strain in the last 48 h | a run or football yesterday → legs count as trained (quads, calves); a long ride → no heavy legs |
| Last session | notes, what was skipped, RIR 0 everywhere | skipped muscles come first; RIR 0 on most sets → keep loads, don't raise |
| Body composition | fat % and lean mass trend | recomposition stalled → more steps/zone-2, not more sets; say food decides it |
| Labs | markers off target (`status`) | high LDL / low HDL / high glucose or triglycerides → add or lengthen zone-2 cardio (20–30 min); nothing heavier |
| Meals | scores and protein in the analyses | low protein or low scores → one line about food in the rationale; never change loads for it (how they eat over weeks: nutrition-review) |
| Injuries | active `injuries` and their notes | never load the area; pick a variant that spares it (e.g. neck: no shrugs, no heavy bar on the traps) |

## 3. Decide the day
- First the readiness from the table above (wearable, sleep, flags, yesterday's sport); it sets how hard the day
  is. Then the muscles (recovery and the week); then the exercises.
- Start from `program.next_day`. If its main muscles are `fatigued` (red), say it and propose the freshest
  alternative (another program day, or `ready` muscle groups); don't silently change their split.
- Never load an injured area (`injuries`); skip `disliked` exercises.
- Volume: 3–4 hard sets per exercise, ~10–20 hard sets per muscle per week. Favor muscles behind the weekly
  target; don't pile on a muscle already over it.
- Time: fit `session_minutes`. Rough cost: 5–8 min per exercise of 3–4 sets with rest, plus the warm-up/cardio
  they usually do. Usually 6–9 exercises. When `coach_notes` ask for more (e.g. "always 10, most important
  first"), write that many ordered by priority, mark the ones past what fits as optional in their note, and
  say in the rationale where the core ends. Keep optional ones light on muscles already near the weekly cap.
- Order: cardio warm-up if they do it, then compounds (heaviest first), then isolation, abs/core last.

## 4. Pick the exercises
```bash
make catalog-search-remote U=<u> Q="prensa" PLACE=gym          # id, name, muscle, equipment, mechanic, staple
make catalog-search-remote U=<u> MUSCLE=hamstrings EQUIPMENT=dumbbell PLACE=gym
```
- Prefer what they already do (in `exercises`): progression needs history.
- Mix equipment: free weights (dumbbells, barbell) and machines/cables. Not a day of only machines.
- One new exercise at most per session or two, with a calibration note.
- Map their own names from logs to catalog ids and say how you mapped any you're unsure of.

## 5. Loads and reps (double progression)
- Rep ranges by goal: hypertrophy 6–10 compound / 10–15 isolation; strength 3–6 compound; health 8–15.
- **Load check, set by set, for every exercise.** Before writing a load, read ALL its sets in the last session
  and the one before: they are in `sessions[].exercises[].sets`, already in the JSON. `last_top` alone hides a
  top load that lasted one set. Only if its `last_date` is older than `sessions` reaches:
  `make -s tool-remote U=<u> T=get_exercise_history A='{"exercise_id":"<id>"}'` (`sets`, newest day first,
  warm-ups not marked; `e1rm_trend`).
  1. Working load = the heaviest one held for 3+ sets (for all of them, if they did fewer). A top load held for
     1–2 sets before dropping is not it. A pyramid has none: take the load with most sets in the range, say so.
  2. All its sets at the top of the range at the target RIR or better → up one step (machines and barbell
     ~2.5–5 kg, dumbbells to the next pair, ~1–2 kg; an `assisted_machine` goes down, its kg are help).
     Otherwise the same load, +1 rep.
  3. Below the working load only with the reason written in the item's note: red recovery, tired today, injury,
     or a last session well below the range (−5–10%).
- **Numbers from another day get the same check again.** A plan or proposal made earlier carries that day's
  fatigue; logged sets are evidence, proposals are not.
- RIR: 1–2 on compounds, 0–1 on isolation. Beginners 2–3.
- New exercise: a conservative start (about 60–70% of a related lift they know, per hand for dumbbells) and a
  note "calibra: si salen fáciles, sube". Or leave `weight_kg` out and the app suggests calibration.
- Cardio: `minutes: [lo, hi]` and the settings in the note (incline, speed).

## 6. Write, check, save
Plan YAML (in /tmp, not the repo):
```yaml
# made-up example values
date: 2026-01-15
focus: Pierna + abdomen
program_day: next        # this is the rotation's day: finishing it moves the program on (or a day's name)
rationale: Cargas de tus últimos días de pierna; máquinas y mancuernas
items:
  - {exercise: "3666", sets: 1, minutes: [10, 15], note: "Inclinación 10, velocidad 5."}
  - {exercise: "0739", sets: 4, reps: [8, 12], rir: 1, weight_kg: 100, note: "Tu prensa: 95 kg × 12/12/12 (8 ene): sube."}
  - {exercise: "0410", sets: 3, reps: [8, 10], rir: 2, weight_kg: 10, note: "Nuevo: 10 kg por mano para calibrar."}
```
- Every item gets a note with the evidence: their last sets and date, or why it's new.
- `make plan-remote U=<u> FILE=/tmp/plan.yaml DRY=1` → fix anything it rejects (unknown id, out-of-range values).
- `rationale` says in one or two lines what decided the day, with numbers (red muscles, what's behind, the
  wearable, a lab marker if it changed the cardio).
- Show the plan as this control table, one row per exercise (made-up values):

  | Exercise | Last session's sets | Proposed | Reason | Muscle, 7 days + today / cap |
  |---|---|---|---|---|
  | Leg press | 8 Jan: 95 × 12/12/12, RIR 1 | 4 × 8–12 @ 100 kg | all at the top: one step up | quads 9 + 4 / 20 |

  (`week.hard_sets_by_muscle` + this plan's sets / the top of `week.target_hard_sets`.) Under it: the muscles in
  red and how the plan treats them; each standing rule in `coach_notes`, met or why not; what changed and what's
  new.
- Ask only if a choice is really theirs (e.g. skipping a red muscle group); otherwise save:
  `make plan-remote U=<u> FILE=/tmp/plan.yaml`, then delete the temp file.
- The plan appears in Today/Train and in the WhatsApp morning message. They can still swap anything on the spot.

## Don'ts
- Don't invent loads without data; say "calibrar" instead.
- Don't overwrite an active or completed day, and don't move the program's rotation by hand.
- Don't print or commit secrets, personal logs or the context JSON.
