# Training timelapse GIF — short design

## Intent
A GIF that plays a person's training history day by day: the body map (front and back) with each muscle lit
by how hard it was trained that day. It is fun to watch and share, and it shows at a glance which muscles get
worked often and which get forgotten. It is a function, not a screen.

## Goals
- One frame per day, from the person's first workout (or `--from`) to today (or `--to`), rest days included.
- Each muscle region is filled by that day's **hard sets** for the muscle: primary muscle counts 1, each
  secondary 0.5 (the same weighting as recovery and the weekly bars). Zero → the "untrained" grey; more sets →
  brighter, one hue, with the brightest step at 8 or more sets.
- Each frame shows the date (in the person's language) and the day's total hard sets, plus a small legend.
- About 4 frames per second; the last frame is held about 2 s. Around 600 px wide.
- `fitos --user <name> timelapse [--from YYYY-MM-DD] [--to YYYY-MM-DD] [--out PATH|-]` and
  `make timelapse-remote U=<name> [FROM=…] [TO=…]`, which builds it on the server and writes it to
  `~/Downloads/` on the machine that ran `make`.

## Non-goals
- No web page, no WhatsApp command, no recovery or weekly-volume view, no video formats.

## Anti-goals
- The GIF is health data: never written into the repository, and nothing is left behind on the server.
- A day only counts what was logged on that day (no future sessions bleeding into past frames).

## Constraints
- No new Python dependencies: SVG frames from the existing body-map renderer (`web/bodymap.py`), rasterized
  and assembled with the `ffmpeg` already in the image (librsvg for SVG, palettegen/paletteuse for the GIF).
  The image has DejaVu fonts, so SVG text renders.
- Runs as the person (`tenancy`), arm64 and amd64. Strings through `_()` with English entries.
- A range is capped (about a year of frames); longer asks for `--from`.

## Approaches
1. **Chosen:** a CLI command plus a `make` target, reusing the body-map SVG and ffmpeg — "a function, not
   something in the interface".
2. A one-off script run by hand: not reusable, not tested. Dropped.
3. A button on Progress or a WhatsApp command: the person asked for no interface. Dropped.

## Decided with the person
- Intensity of the day's training (not recovery, not the 7-day volume), one frame per day, delivered as a
  file to their machine.

## Left to the builder
- The exact hue and step thresholds (checked for contrast on the dark background), caption layout, frame
  timing within the targets above, and how the frames are streamed back over ssh.
