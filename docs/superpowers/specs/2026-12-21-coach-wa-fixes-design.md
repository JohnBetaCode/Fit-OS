# WhatsApp coach: understand what was done, confirm reliably, find exercises

Status: approved in chat (2026-12-21).

## Why

A real gym session in the WhatsApp group showed the coach failing in four ways:
- a message with numbers that wasn't a set ("Hice elliptical 20min") got the canned "Didn't get the set" and
  never reached the coach;
- an elliptical added by the coach became 3 × 6–10 reps, so its minutes had nowhere to go;
- every new message replaced or dropped the pending change, each "sí" applied one change, and the coach never
  learned what a "sí" applied, so it listed applied changes as pending and once said "queda registrado" when
  nothing had been applied ("Siiii hp" wasn't read as a yes);
- the exercise search needs every word in the name, so "curl bajo polea", "triceps v-grip" or "single arm
  triceps pushdown" found nothing and the coach picked wrong exercises.

Success: the same session would have gone through with one "sí", the elliptical logged as 20 minutes, and the
right exercises found on the first try.

## Goals

1. **Text in a live session.** When the set parser can't read a message and the coach is available, the message
   goes to the coach instead of the canned reply. With the coach off, the canned reply stays.
2. **Logging what was done needs no confirmation.** `log_set` and `log_cardio` with an `exercise_id` that isn't
   in today's plan add it to the live session first (a record of what happened, not a plan change). With no live
   session but a workout of today already closed, they append to that workout (as the web's "add a forgotten
   set" does), cardio included.
3. **Cardio is timed.** An exercise added during a live session that is cardio (`load_kind == "duration"` and
   pattern `cardio`, the rule `week.add_item` already uses) becomes 1 × minutes, like before the start.
   `add_exercise` takes an optional `minutes` (0 = the default) for it.
4. **Confirmations.**
   - Pending changes add up across coach turns for 30 minutes (refreshed by each new one); one "sí" applies them
     all, one "no" drops them all. Other messages no longer drop them.
   - Every coach reply that leaves changes pending ends with a line written by the code, not the model:
     "⏳ Pendiente: A; B. ¿Lo hago? (sí/no)".
   - The coach's context card says what the last answer did (applied, cancelled, expired, failed) once, then
     forgets it, and lists what is still pending.
   - Yes/no is read tolerantly: stretched letters ("siiii", "daleee", "nooo"), more yes words ("sip", "sisas",
     "listo", "de una", "obvio", "hagale", "venga", "correcto") and filler words after it ("hp", "parce", "bro",
     "pues", "todo", "todos"). Anything with content ("sí, el primero", "sí pero con 40") still goes to the coach.
   - The prompt says: never claim a change is done; the app applies it on "sí" and the card says what happened.
5. **Search.** The coach's `search_exercises` first runs today's all-words search; if that finds nothing, it
   ranks by how many query words match (accents folded, stop words dropped, a small Spanish/English synonym
   list: polea/cable, mancuerna/dumbbell, máquina/machine/lever, un brazo/single/one arm, elíptica/elliptical,
   bajo/low, alto/high…). Results carry both names (`name_es`, `name_en`). The web's search doesn't change.

## Non-goals

- A different model for the coach (Haiku stays; a stronger model is a separate, paid decision).
- Changing the web chat's pending buttons beyond sharing the same pending rules.
- Messages written in another chat never reach the app; nothing to do there.

## Anti-goals

- A "sí" applying something the person didn't see listed: the code line is the guard.
- Logging something the person didn't say they did.

## Constraints

- Strict tool schemas stay under `STRICT_SCHEMA_BUDGET` and the 16 union-typed parameters; new tools or params
  are tried against the live API from the server before deploying.
- Append-only coach threads: the stored assistant content is what the API returned; the pending line goes only
  into the text sent to WhatsApp/web.
- Every new user-visible string has its English entry.

## Approaches considered

- *Ask the model to track pending changes better* (prompt only): cheapest, but today's failure was the model
  believing stale history; only code can say what is pending. Rejected.
- *Make the confirm flow per message (today's design) and fix only the yes words*: keeps "one sí per change"
  friction that the session showed. Rejected.
- *Accumulate pending changes with a code-written list* (chosen): the list the person answers is always the
  true one.

## Left to the builder

Exact synonym list and stop words, the wording of the pending line, where the outcome is kept in the pending
pref, test names.
