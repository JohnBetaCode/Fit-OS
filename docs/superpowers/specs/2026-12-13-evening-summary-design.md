# Evening summary (WhatsApp) — short design

## Intent
At the end of each day the person gets one WhatsApp message in their group: how the day's workout went, what
they ate against their targets, and a picture of the body map showing which muscles are fatigued, recovering
or ready. It closes the loop the morning plan opens, without opening the dashboard.

## Goals
- Daily at `evening_summary_hour` (default 19:30), rest days included, toggled and timed in Settings
  (`evening_summary_enabled`, default on), like the morning plan and the Sunday summary.
- Content:
  1. Workout: the existing close-of-session numbers (minutes, sets, kg, PRs, what was skipped); or "rest"
     (or the marked day: sick, travel…) when nothing was logged.
  2. Food: the day's kcal and macros from meal photos against the targets, the number of meals, and a nudge
     when meals are missing.
  3. Recovery: muscles grouped as fatigued / recovering / ready.
  4. A short comment: written by the coach LLM when it is available; otherwise 2–3 rule-based notes.
- An image of the recovery body map (front and back), sent as a photo with the text as its caption.

## Non-goals
- No web preview page, no change to the morning message or the Sunday summary.
- No new data: everything comes from existing modules (session summary, nutrition, recovery, day marks).

## Anti-goals
- The message must never depend on the LLM: LLM off, out of budget, failing, slow or refusing → the
  deterministic notes go out. The LLM never invents numbers; it only comments on the numbers it is given.
- A broken image must not block the text: render failure → text-only message.
- Never sends twice a day (job_runs idempotency) and never hours late (same 3 h window as the morning plan).

## Constraints
- One process, runs inside `tenancy.as_user` per account (scheduler loop). Strings bilingual via `_()` with
  English entries. Runs on arm64 (Jetson) and amd64 with no new Python dependencies.

## Approaches
1. **Chosen:** a scheduler job that builds the text from existing services and rasterizes the same body-map
   SVG the web draws, with the `ffmpeg` already in the image (Debian build includes librsvg). Image goes
   through the existing outbox `enqueue_media(kind="image")`.
2. Headless browser screenshot of `/progreso/cuerpo`: needs Chromium in the image (heavy on the Jetson,
   slow, plus a signed-in session). Dropped.
3. A Python imaging library (Pillow/cairosvg/resvg): a new dependency for something ffmpeg already does.
   Dropped.

## Decided by the person
- The comment is written by the coach agent (option 2), but the feature must work while the agent is not
  configured (fallback to rule-based notes).
- 19:30, sent to the same group as the other reports.

## Calls left to the builder (marked as Claude's calls)
- Rule-based notes (at most 3, in this order): missing meal photos; protein under 80 % of target (on a day
  with ≥ 3 meals); kcal more than 15 % off target (≥ 3 meals); workout longer than 1.5 × `session_minutes`;
  sleep/energy ≤ 2 in today's workout note.
- The PNG is written to the person's data dir (`users/<name>/reports/evening-YYYY-MM-DD.png`), literal colors
  (librsvg has no CSS variables), no text inside the image (legend lives in the caption).
- WhatsApp caption limit: if the caption would pass 1000 characters, send the image with a short caption and
  the full text as a separate message.
- LLM call: `parse` with a small structured output (`comment: str`), effort low, 45 s timeout, purpose
  `evening_summary`.
