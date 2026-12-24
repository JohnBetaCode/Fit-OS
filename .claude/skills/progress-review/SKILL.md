---
name: progress-review
description: "Use when the person asks how their training is going over weeks in Fit-OS, not today: progress towards their goal, whether the plan works, whether they are stalled (\"¿cómo vamos?\", \"¿cómo vamos con el plan?\", \"¿estoy progresando?\", \"¿voy bien para mi meta?\", \"am I progressing?\", \"monthly review\"). Read-only. Not for today's workout in progress (\"¿cómo voy?\", session-status), one finished workout (session-review), food (nutrition-review) or writing a day's plan (plan-day)."
---

# Are they progressing towards their goal?

Weeks, not days: one workout, one weigh-in or one bad night is noise. Always the same seven parts, so this review
can be put next to the last one. Franc, with numbers, no praise without one.

Account and server as in the plan-day skill. Answer in the chat, in their language. Health data: temp files in
/tmp, deleted after; never commit or paste the JSON. This skill changes nothing.

## 1. Read
Calls go one at a time, several seconds each on a small server: give the command a 10-minute timeout.
```bash
U=<u>; D=/tmp/fitos-progress; rm -rf $D; mkdir -m 700 $D
t() { make -s tool-remote U=$U T=$1 A="${2:-}"; }
# four 7-day windows, newest first: `week` ends on DATE
for d in <today> <7 days ago> <14 days ago> <21 days ago>; do
  make -s context-remote U=$U DATE=$d > $D/week-$d.json
done
t get_plans '{"from":"<27 days ago>","to":"<today>"}' > $D/plans.json
t get_composition '{"days":30}'; t get_composition '{"days":90}'
t get_rest_summary                                 # wearable; {"active": false} without one
```
```bash
python3 - /tmp/fitos-progress <<'EOF'
import glob, json, sys
from collections import Counter
from datetime import date, timedelta
weeks = [json.load(open(f)) for f in sorted(glob.glob(f"{sys.argv[1]}/week-*.json"), reverse=True)]
now, p = weeks[0], weeks[0]["profile"]
today = date.fromisoformat(now["today"])
print("goal", p["goal"], "|", p["goal_notes"], "|", p["coach_notes"])
print("newest finished workout", now["sessions"][0]["date"] if now["sessions"] else None, "| live", (now["live"] or {}).get("state"))
trained = {s["date"] for s in now["sessions"]}
print("target sets per muscle and week", now["week"]["target_hard_sets"], "| hard sets, newest week first (cardio blocks among them):")
cardio = []
for w in weeks:
    lo, hi = w["week"]["window"][:10], w["today"]
    cardio.append(Counter(e["muscle"] for s in now["sessions"] if lo <= s["date"] <= hi
                          for e in s["exercises"] for x in e["sets"] if "min" in x))
for m in sorted({m for w in weeks for m in w["week"]["hard_sets_by_muscle"]}):
    print(f"  {m}:", " ".join(f"{w['week']['hard_sets_by_muscle'].get(m, 0):g}({c[m]})" for w, c in zip(weeks, cardio)))
days = [today - timedelta(days=i) for i in range(28)]
sched = {d.isoformat() for d in days if d.strftime("%a").lower() in p["schedule"]} - ({today.isoformat()} - trained)
span = {d.isoformat() for d in days}
print(f"scheduled days trained {len(sched & trained)}/{len(sched)}, other days {len((trained & span) - sched)}, goal {p['days_per_week']}/week")
print("scheduled and not trained", sorted(sched - trained))
print("plans", Counter(x["status"] for x in json.load(open(f"{sys.argv[1]}/plans.json"))))
print("lifts with an e1RM, most trained first:")
for e in sorted((e for e in now["exercises"] if e["kind"] == "e1rm"), key=lambda e: -e["sessions"])[:15]:
    print(" ", e["id"], e["name"], e["muscle"], e["sessions"], "sessions, last", e["last_date"])
EOF
```
Pick 4–6 main lifts from that list, still in use, compounds first and one per pattern (push, pull, squat or press,
hinge), and read each trend:
```bash
for id in <id> <id> <id> <id>; do
  make -s tool-remote U=<u> T=get_exercise_history A='{"exercise_id":"'$id'"}' | python3 -c 'import json,sys
d=json.load(sys.stdin); print(d["exercise"]["name"], d["e1rm_trend"])'
done; rm -r /tmp/fitos-progress
```

### What the numbers mean
- **Volume** counts 1 per hard set for the main muscle and 0.5 for each secondary. Each cardio block also counts
  as one set for the machine's muscle (glutes, quads): that is the figure in brackets, take it off before judging.
- **e1RM** (`e1rm_trend`: `[date, kg]`, the last 12 days with that lift) only exists for sets with reps + RIR ≤ 12
  and reads a missing RIR as 0, so starting to log RIR looks like a jump. Compare the average of the first two or
  three points with the last two or three, never one day with another; within ±3 % is flat. For lifts done with
  more reps, compare sets in `sessions` instead (same load, more reps). On an `assisted_machine` the kg are help:
  fewer is progress.
- **Composition**: `d_weight`, `d_fat`, `d_lean` are the average of the last 14 days minus that of the first 14,
  and `verdict` reads them (`recomp`, `lean_gain`, `bulk`, `fat_gain`, `cut_losing_lean`, `steady`; `few` or
  `none` = not enough weigh-ins). 30 days is what is happening now, 90 where it comes from: if they differ, say both.
- **Wearable** (`tiles`): `now` is the last 7 days, `base` their own 60 days before, `pct` the relative change.
  Lower is better only for `rhr`. `flags`: days with illness signals. Calories burned are not used here: food
  goes to nutrition-review.
- **Plans** in the past: `completed`, `skipped` (rest or paused), `proposed` (written, never started).
- Sick and travel days marked in the app are in no tool: look at `sessions[].notes`, and ask about a gap before
  calling it lack of discipline.

## 2. Answer, always these seven parts
Start with the date of the data: newest workout, last weigh-in (`last`), wearable day (`tiles.day`), and what is
missing or not synced yet (today's workout still open, no recent weigh-in, no wearable).
1. **Goal**: `goal`, plus any target in `goal_notes` or `coach_notes`.
2. **Body composition**: weight, fat and lean mass, 30 and 90 days, number of weigh-ins.
3. **Strength**: a table with the main lifts: e1RM then → now, %, up / flat / down.
4. **Volume**: a table with sets per muscle for the four weeks against the target: under, in, over.
5. **Adherence**: scheduled days trained, sessions per week against `days_per_week`, days off the schedule.
6. **Recovery**: recovery, HRV, resting pulse and sleep against their baseline; flags.
7. **Verdict and lever**: one line per goal (on track / flat / off track / not enough data) with the number that
   decides it, then ONE lever.

| Goal | On track when |
|---|---|
| `recomp` | fat down 0.3 kg or more with lean mass held (`recomp`), or lean mass up with fat steady (`lean_gain`) |
| `fat_loss` | fat down, lean mass held, e1RM not falling |
| `hypertrophy` | lean mass and e1RM up, most muscles inside the target sets |
| `strength` | e1RM of most main lifts up more than 3 % |
| `health` | scheduled days met, cardio every week, resting pulse and HRV at their baseline or better |

**The lever** is the first of these that fails, stated as something to do next week with a number:
1. Under ~80 % of the scheduled days trained → adherence (fewer, fixed days beat a better plan).
2. Recovery and HRV well below baseline, or illness flags → an easier week or more sleep before more work.
3. The goal is about fat or lean mass and composition isn't moving → food: run nutrition-review.
4. Muscles under or over the target for 3+ of the 4 weeks → move sets from the ones over to the ones under.
5. Main lifts flat → change rep range or variant, and let plan-day write it.

Nothing fails → the lever is to keep the plan as it is; say so.

## Don'ts
- Don't list the other levers "in case": one, and why it goes first.
- Don't fill a missing part with a guess: write "no data" and what would provide it.
- Don't write plans or change data here.
