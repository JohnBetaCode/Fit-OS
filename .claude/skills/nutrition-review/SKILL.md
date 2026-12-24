---
name: nutrition-review
description: "Use when the person asks about their food in Fit-OS over days or weeks: how their diet is going, whether they eat enough or too much, protein, or why the scale isn't moving (\"¿cómo voy con la comida?\", \"revisa mi nutrición\", \"¿estoy comiendo suficiente proteína?\", \"¿por qué no bajo de peso?\", \"how's my diet?\"). Read-only: checks logged meals against the energy they burn and what the scale did. Not for training progress as a whole (progress-review), one workout (session-review, session-status) or writing a day's plan (plan-day)."
---

# Review how they eat, against the scale

The core is an energy balance: what they eat minus what they burn implies a weight change; the scale says what
really happened. Agreement makes the numbers trustworthy; a gap is the finding. Every input is an estimate
(meal photos and wearables are each easily 20 % off), so give ranges and say what is not known.

Account and server as in the plan-day skill. Answer in the chat, in their language. Meals, weight and labs are
health data: temp files in /tmp, deleted after; never commit or paste the JSON. This skill changes nothing.

## 1. Read
The window is 28 days ending two days ago. `day_kcal` is partial today and yesterday's is still revised by later
syncs, so neither counts. Calls go one at a time, several seconds each on a small server: give the command a
10-minute timeout.
```bash
U=<u>; FROM=<29 days ago, YYYY-MM-DD>; TO=<2 days ago>
D=/tmp/fitos-food; rm -rf $D; mkdir -m 700 $D
t() { make -s tool-remote U=$U T=$1 A="${2:-}"; }
make -s context-remote U=$U > $D/context.json
t get_meals > $D/today.json                      # today's meals, and the `targets`
t get_wearable_days '{"from":"'$FROM'","to":"'$TO'","kinds":["day_kcal"]}' > $D/kcal.json
t get_body_metrics > $D/weight.json              # weight_kg, the last 120 weigh-ins
t get_composition '{"days":30}' > $D/composition.json
t get_labs '{"keys":["ldl_c","hdl_c","triglycerides","apob","glucose_fasting","hba1c"]}' > $D/labs.json
# one call per day that has meal photos (the list has the dates, not the analyses)
for d in $(make -s photos-remote U=$U KIND=meal | python3 -c 'import json,sys
print(*sorted({json.loads(x)["date"] for x in sys.stdin if x.strip()}))'); do
  [[ $d < $FROM || $d > $TO ]] || t get_meals '{"day":"'$d'"}' > $D/meals-$d.json
done
```
- `profile.coach_notes`: the typical day of eating they wrote, if any. `profile.goal`, `goal_notes`.
- `get_meals`: `meals[].analysis` (dish, estimate, what to improve), `day_totals`, `targets` (null without a
  weight). `targets.kcal` is already adjusted to the goal: it is what to eat, not what they burn.
- `day_kcal`: the whole day's energy, basal included. No wearable → `days` is empty: estimate the expenditure as
  `targets.kcal` ÷ the goal's factor (fat_loss 0.80, recomp and health 1.00, strength 1.05, hypertrophy 1.10).
- `get_composition`: `d_weight`, `d_fat`, `d_lean` compare the average of the first and the last 14 days of the
  range, so they span about two weeks, not 30 days. Null with too few weigh-ins.
- `get_labs`: `categories[].cards[]` with `name`, `value`, `status`, `date`. Often empty.

## 2. Work out the balance
```bash
python3 - /tmp/fitos-food <29 days ago, YYYY-MM-DD> <<'EOF'
import glob, json, re, sys
from datetime import date
from statistics import fmean
D, FROM = sys.argv[1:]
load = lambda n: json.load(open(f"{D}/{n}.json"))
ctx, targets = load("context"), load("today")["targets"]
trained = {s["date"] for s in ctx["sessions"]}
burn = {d: v["day_kcal"] for d, v in load("kcal")["days"].items() if "day_kcal" in v}
for name, v in (("all", list(burn.values())), ("training", [k for d, k in burn.items() if d in trained]),
                ("rest", [k for d, k in burn.items() if d not in trained])):
    print(f"burned, {name}: {fmean(v):.0f} kcal over {len(v)} days" if v else f"burned, {name}: no days")
full = []
for f in sorted(glob.glob(f"{D}/meals-*.json")):
    m = json.load(open(f))
    n, tot = sum(bool(re.search(r"\d\s*kcal", x["analysis"] or "")) for x in m["meals"]), m["day_totals"]
    print(m["day"], f"{n} meals estimated,", tot["kcal"], "kcal,", tot["protein_g"], "g protein", "" if n >= 3 else "(incomplete)")
    full += [tot] if n >= 3 else []
eaten = fmean(t["kcal"] for t in full) if full else None
print(f"complete days: {len(full)} of 28;", f"mean {eaten:.0f} kcal, {fmean(t['protein_g'] for t in full):.0f} g protein" if full else "no mean")
print("targets", targets, "| weight", ctx["profile"]["weight_kg"])
w = [(date.fromisoformat(x["date"]).toordinal(), x["value"]) for x in load("weight") if x["date"] >= FROM]
if len(w) < 5 or w[-1][0] - w[0][0] < 14:
    sys.exit(f"scale: {len(w)} weigh-ins, too few for a trend")
mx, my = fmean(x for x, _ in w), fmean(y for _, y in w)
sxx = sum((x - mx) ** 2 for x, _ in w)
slope = sum((x - mx) * (y - my) for x, y in w) / sxx  # kg per day
err = 2 * (sum((y - my - slope * (x - mx)) ** 2 for x, y in w) / (len(w) - 2) / sxx) ** 0.5
print(f"scale: {slope * 7:+.2f} ± {err * 7:.2f} kg/week, {len(w)} weigh-ins over {w[-1][0] - w[0][0]} days")
if len(burn) >= 7:  # 7700 kcal ≈ 1 kg of body weight
    b = fmean(burn.values())
    print(f"intake the scale implies: {b + (slope - err) * 7700:.0f} to {b + (slope + err) * 7700:.0f} kcal/day")
    if len(full) >= 5:  # fewer complete days say nothing about the month
        print(f"weight change the logs imply: {(eaten - b) * 7 / 7700:+.2f} kg/week")
EOF
```
- **Complete day** = 3+ meals with an estimate (the app's own rule). A day with none, one or two is a missing
  log: count it as missing; it never enters an average, and never as 0 kcal.
- **Fewer than 5 complete days**: they don't represent the month. Estimate the typical day from `coach_notes`
  (kcal and protein as a range, with the portions you assumed) and use it as the intake, labelled as such. With
  neither, say the intake is unknown and give only what the scale implies.
- **Expenditure** is the mean of all the closed days in the window, training and rest together (rest days burn
  much less). Say which days were averaged. One or two hard days are never "what they burn"; under 7 days, say
  there isn't enough.

## 3. Compare
If what the logs imply falls inside the scale's range, they agree: say so, and that a wide range (few weigh-ins)
is a weak test. Otherwise name the explanations that fit and the test that would separate them; you can't tell
which it is from here. Without a scale trend, compare the logs with `targets.kcal` only, and say so.

| Explanation | Fits when | What would tell |
|---|---|---|
| Meals not logged (snacks, drinks, weekends) | scale above the logs; few complete days, all on weekdays | 7 days in a row with everything logged, weekend included |
| Portions misjudged from photos (oil, sauces, rice) | the gap is there on complete days too | weigh the food for a week and compare |
| The wearable reads high | scale above the logs, and the gap survives two well-logged weeks | same intake for two weeks: the scale gives the real expenditure |
| Water (salt, carbs, sore legs, creatine, cycle) | a jump in 1–3 days, `d_fat` flat | two more weeks, weighing in fasted at the same hour |

When the scale is below what the logs imply, turn it around: portions overestimated, the same plate
photographed twice, a wearable reading low, water lost.

## 4. Answer, in this order
1. **Verdict**, one or two lines, for their goal; the window, and the date of the last weigh-in and meal log.
2. **Logs**: complete, partial and missing days out of 28.
3. **Balance**, a table: eaten (and from what: logs or typical day), `targets.kcal`, burned (which days), change
   that implies, what the scale did, intake the scale implies. Then the explanations, if they disagree.
4. **Protein**: g per day against `targets.protein_g`, and g per kg of body weight. From complete days or the
   typical day only.
5. **Labs**, only if a marker's `status` is `borderline` or `out_of_range`: name, date, and that it is a question
   for their doctor.
6. **One or two levers**: concrete, theirs (a meal they really eat), with the size ("+30 g of protein at
   breakfast"). When logging is what's missing, that is the lever.

Then `rm -r /tmp/fitos-food`.

## Don'ts
- No doses of supplements or medication, no diagnosis, no diet for a condition: send clinical questions, or signs
  of an eating disorder, to a doctor or dietitian.
- Don't log, correct or delete meals here.
