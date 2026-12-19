# Images to the WhatsApp coach — design

## Intent
The person sends any picture to the WhatsApp group and the coach decides what to do with it, the way a human
coach would: a plate of food becomes a logged meal with a calorie estimate, a machine with "add this with 40 kg"
gets added to today's workout, anything unclear gets a "what is this, and what do you want me to do with it?".

Today pictures are filed by caption words only (no caption → progress photo, a meal word → meal photo, anything
else → "I only keep progress and meal photos"), Claude never sees them, and meal estimates are written by hand
outside the app (`fitos photos set --analysis`). Nutrition already sums kcal and macros from the text of each
meal photo's analysis (`photos.meal_card`, Spanish or English labels).

## Goals
1. While the coach is available (`coach.llm.available()`), every image that arrives in the group goes to the
   coach with its caption — with or without a caption — **except** a caption that marks a progress photo (a
   progress word or a pose word, as `photos.caption_kind` and `PHOTO_WORDS` read them today), which is saved
   locally as now and never sent.
2. **Food** → filed as a meal photo with an estimate in the existing format (score /10 with a label, dish,
   ~kcal · protein · carbs · fat, what's good, what to improve), unless the caption says otherwise ("not mine",
   "just asking"). The reply includes the estimate and where the day stands: kcal and protein so far against the
   day's targets, numbers from code (`body.nutrition`).
3. **A body/physique picture** (no caption) → filed as a progress photo.
4. **A machine or equipment with an instruction** ("add this machine with 40 kg") → identify it, find it in the
   catalog, add it to today's plan with that target weight. Changes keep the existing confirmation flow.
5. **Anything else, or unclear** → say what it sees and ask what to do with it.
6. **Corrections by chat**: "it was 200 g of pork, not 150" → the coach rewrites that meal's estimate; the day's
   totals follow (they are computed from the analyses).
7. **Coach unavailable** (off, no key, daily or monthly cap) → exactly today's caption rules. **A failed call** →
   the photo is filed by today's caption rules and the person gets the existing failure message: a photo is
   never left unfiled without the person knowing.

## Non-goals
- Images on the web Coach page; automatic estimates for meal photos uploaded on the web; videos, documents or
  stickers; editing analyses on the web.

## Anti-goals
- A photo the person captioned as progress (or with a pose word) leaving the server.
- An estimate Nutrition can't read (it must parse with `photos.meal_card` and count toward the day).
- The same image sent with different bytes on a later turn: the day's WhatsApp thread is resent on every turn,
  append-only; a changed prefix breaks the prompt cache and the "history is never edited" rule (CLAUDE.md).
- One person's photo reaching another account: images belong to the group owner's account, as today.

## Constraints
- Model: whatever is configured (Haiku 5.5 now); current Claude models read images. Images go as base64 JPEG
  with the long edge at most 1568 px, produced **once per photo** with the ffmpeg already in the image and kept
  next to the photo, so every resend is byte-identical. A format Claude doesn't take (HEIC) or a failed
  conversion → a text block saying the picture couldn't be opened (also identical on every resend).
- Cost: about 1.5k input tokens per image (~US$0.0002 on Haiku), resent from the cache on later turns of the
  day; a meal turn ≈ US$0.001. All of it counts toward the monthly budget.
- The API takes at most 20 strict tools (12 today; this adds 2 → 14).
- Every user-visible string through `_()` with English entries; the estimate's labels in the person's language.
- Logging tools act directly; plan changes go through the existing proposal/confirmation flow.

## Approaches
1. **Chosen — everything through the coach, one path.** The image is saved first as an unfiled photo, the coach
   gets one turn with the image, the caption and the photo's id, and acts with tools (two new, one read, one
   extended). Covers food, machines, questions and corrections with the coach's existing loop and confirmation
   flow.
2. **Classify first, then act** — a cheap structured call says meal / body / machine / other; meals are
   estimated by their own call, the rest goes to the coach. A bit more predictable for food, but two paths, more
   code, and "unless I say otherwise" is handled worse. Dropped.

## Decided with the person
- Any image, with or without a caption, goes to the coach, which decides; food → meal + estimate unless told
  otherwise; a machine with an instruction → do it; unclear → say what it is and ask.
- Corrections go through the chat.
- Progress-captioned photos stay on the server; captionless pictures go to the coach.
- With the coach off or out of budget, today's behavior.

## How (my calls; the builder may refine)
- **Routing** (`wa/router.handle_media`): progress/pose caption → today's local save. Otherwise, if the coach is
  available: download, save as a photo of a new kind **`inbox`** (unfiled), and call
  `coach_reply(caption, channel="wa", photo_ids=[id])`; enqueue its reply. Otherwise today's rules.
  `coach_reply` must tell the router whether the call failed, so it can file the photo by caption rules.
- **The turn**: the user message holds an image *reference* block `{"type": "image", "source": {"type":
  "fitos_photo", "photo_id": N}}` and a text block `"[photo #N] <caption, or a note that there was none>"`.
  The stored content stays small; `_history` expands each reference to a base64 block from the stored JPEG copy
  at send time, so the bytes are identical on every turn.
- **Tools** (`coach/tools.py`):
  - `file_photo(photo_id, kind: meal | body | inbox, pose: front | side | back | null, note: string | null)` —
    log, strict.
  - `set_meal_estimate(photo_id, day | null, score 0–10, label, dish, kcal, protein_g, carbs_g, fat_g, good,
    improve)` —
    log, strict. Files the photo as a meal, writes the analysis through a formatter with `_()` labels (the
    format `meal_card` reads), returns the day's totals against the targets.
  - `get_meals(date | null)` — read: the day's meal photos (id, time, the analysis lines) and the totals against
    the targets, so a correction can find an earlier meal.
  - `add_exercise(exercise_id, weight_kg: number | null)` — the optional target weight of the new plan item.
- **System prompt** (both languages): the image rules above; never estimate food the person says isn't theirs;
  ask when unsure; photo ids are for tools, not for the person.
- **"inbox" photos**: not in the progress or meal galleries; filing moves them there.
- **Web Coach page**: a user message that carried an image shows a 📷 mark with its caption.

## Settled after the builder check (my calls; the person can overrule)
1. **What stays local.** A picture stays on the server (today's progress save, never sent) only when its
   caption is explicitly a progress mark: it contains a progress word (`progreso`, `progress`), or it is made
   only of pose words (`frente`, `perfil`, `espalda`, …), or it is exactly a photo word (`foto`). Everything
   else goes to the coach — including a pose word inside a longer caption ("máquina de espalda 40 kg") and a
   caption that merely starts with "foto" ("foto de esta máquina…"). This replaces today's first-word rule
   for the coach path only; with the coach unavailable, today's rules apply unchanged.
2. **Several images (an album, or back to back): one coach turn per image**, in arrival order, each with its
   own reply. No grouping window. Captionless follow-ups still see the day's thread, so "add these machines"
   on the first picture carries to the next ones. Known limit: a newer plan proposal replaces an unconfirmed
   older one (the existing proposal flow).
3. **A machine not in the catalog**: the coach proposes the closest catalog match or asks; it never creates
   exercises (no custom-exercise tool).
4. **`inbox` photos** are kept like any photo (the person's data, on the server only), hidden from both
   galleries, listed by `fitos photos list`. A photo deleted while today's thread still refers to it expands
   to a fixed "picture deleted" text block from then on (rare; costs one cache miss that day).
5. **A late meal** ("last night's dinner", after midnight): `set_meal_estimate` takes an optional `day`
   (null = the day the photo was saved), which also moves the photo's `taken_on`; the day's totals it returns
   are for that day.

## Left to the builder
- The prompt wording, the JPEG copy's name and place, how the Coach page marks images, timeouts, whether
  `inbox` photos appear in `fitos photos list`.
