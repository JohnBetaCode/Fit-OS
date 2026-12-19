# Training Timelapse GIF Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `fitos timelapse` / `make timelapse-remote` produce a GIF with one body-map frame per day, each
muscle lit by that day's hard sets.

**Architecture:** A new module `training/timelapse.py` computes per-day hard sets per muscle and draws each
frame with the existing body-map renderer (`web/bodymap.py`, which gains an optional caption band); ffmpeg
(already in the image) rasterizes the frames and assembles the GIF. A CLI subcommand writes the file (or
stdout), and a `make` target streams it from the server into `~/Downloads/`.

**Tech Stack:** Python 3.12, SQLAlchemy 2, ffmpeg (librsvg, palettegen/paletteuse), pytest, GNU make.

**Spec:** `docs/superpowers/specs/2026-12-18-training-timelapse-design.md`

## Global Constraints
- Hard set = `metrics._is_hard`; weights = `recovery._contribs` (primary 1.0, each secondary 0.5).
- Brightness steps by the day's sets per muscle: 0 → untrained grey (`MAP_COLORS["none"]`); (0, 2], (2, 4],
  (4, 6], (6, 8) → steps 1–4; ≥ 8 → step 5. One hue, brighter with more sets, readable on `MAP_COLORS["bg"]`.
- 4 frames per second, last frame held 2 s, 600 px wide. At most 400 days per GIF.
- The GIF is health data: never under the repository; temp frames in a `TemporaryDirectory`; the `make`
  target writes only to `~/Downloads/` on the machine that runs it and removes a partial file on failure.
- No new Python dependencies. Strings through `_()` (reuse `"{n} series duras"`); dates with
  `core.timeutil.fmt_date` plus the year.

## Review Focus
1. A person with no workouts → a clear error, no file written.
2. A range over 400 days, or `--to` before `--from` → a clear error asking for a shorter range.
3. ffmpeg missing or a frame that fails to rasterize → an error, and no half-written GIF at `--out`.
4. A day whose only sets are warm-ups or RIR ≥ 5 → the frame is dark (nothing counts as hard).
5. The evening summary's picture is unchanged when no caption band is asked for.

---

### Task 1: Per-day intensity and the frame picture

**Files:**
- Create: `app/fitos/training/timelapse.py`
- Modify: `app/fitos/web/bodymap.py` (`standalone_svg`)
- Test: `app/tests/test_timelapse.py` (new)

**Interfaces:**
- Produces: `day_sets(db, start: date, end: date) -> dict[date, dict[str, float]]` (inclusive end; days without
  hard sets are absent); `level(sets: float) -> int` (0–5); `GLOW: tuple[str, ...]` (6 colors, `GLOW[0] ==
  MAP_COLORS["none"]`); `frame_svg(sex: str | None, day: date, sets: dict[str, float]) -> str`;
  `standalone_svg(figs, width=900, footer: str = "", footer_h: int = 0) -> str` (the footer markup is drawn in a
  band of `footer_h` units below the 1448×1448 figures; defaults give today's output).

- [ ] **Step 1: Write the failing tests** (`world`-style setup from `test_coach_and_pages.py`; sessions with
  `WorkoutSession(date=…)` and `WorkoutSet` rows on factory exercises — `pushup` is chest with triceps
  secondary):

```python
def test_day_sets_weights_primary_and_secondary(db):
    # day D: 2 hard pushup sets (rir 2), 1 warm-up, 1 set at rir 5
    assert timelapse.day_sets(db, D, D) == {D: {"chest": 2.0, "triceps": 1.0}}

def test_day_sets_stays_in_range(db):
    # a session on D + 1 is not in day_sets(db, D, D); a day with only a warm-up is absent
    ...

@pytest.mark.parametrize(("sets", "lvl"), [(0, 0), (0.5, 1), (2, 1), (2.5, 2), (6, 3), (7.5, 4), (8, 5), (12, 5)])
def test_level_steps(sets, lvl):
    assert timelapse.level(sets) == lvl

def test_frame_has_the_date_and_the_brightest_step(db):
    svg = timelapse.frame_svg("male", D, {"chest": 9.0})
    assert fmt_date(D) in svg and str(D.year) in svg and timelapse.GLOW[5] in svg
    rest = timelapse.frame_svg("male", D, {})
    assert not any(c in rest for c in timelapse.GLOW[1:])

def test_standalone_svg_without_footer_is_unchanged():
    assert 'viewBox="0 0 1448 1448"' in bodymap.standalone_svg(bodymap.figures(None, {}, {}, {}))
```

- [ ] **Step 2: Run and watch them fail** — `cd app && . .venv/bin/activate && pytest -q tests/test_timelapse.py`
  → `ModuleNotFoundError: fitos.training.timelapse` (the footer test may already pass: fine, it guards).

- [ ] **Step 3: Implement** `timelapse.py` (`day_sets` over `metrics._sets_between(db, start, end + 1 day)`;
  `frame_svg` fills each muscle with `GLOW[level(sets)]` via `bodymap.figures(sex, fills, {}, rank=sets)` and a
  footer with the date + year, `_("{n} series duras", n=<day total>)` and a 6-swatch legend "0 … 8+") and the
  `footer`/`footer_h` parameters in `standalone_svg`. Pick the `GLOW` hue with the dataviz skill's validator
  against `MAP_COLORS["bg"]`.

- [ ] **Step 4: Run green** — `pytest -q tests/test_timelapse.py tests/test_evening.py` (or whichever file
  covers the evening picture: `grep -l standalone_svg tests`) → all pass.

- [ ] **Step 5: Commit** `feat(training): per-day intensity frames for a timelapse`.

### Task 2: The GIF, the command and the make target

**Files:**
- Modify: `app/fitos/training/timelapse.py`
- Modify: `app/fitos/cli_domain.py` (parser next to `export`, handler next to `_export`)
- Modify: `Makefile` (next to `photos-remote`)
- Modify: `docs/usage.md` (one line where the other `make …-remote` commands are listed; none → the commands
  section)
- Test: `app/tests/test_timelapse.py`

**Interfaces:**
- Consumes: `day_sets`, `frame_svg` (Task 1); `bodymap.rasterize(svg, out) -> bool`.
- Produces: `MAX_DAYS = 400`; `frames(db, start: date | None, end: date | None) -> list[str]` (defaults: first
  `WorkoutSession.date`, `local_today()`; raises `ValueError` with a readable message for no workouts, `end <
  start`, or more than `MAX_DAYS` days); `render_gif(svgs: list[str], out: Path, fps: int = 4, hold_last_s:
  float = 2.0) -> Path` (raises `RuntimeError` when ffmpeg is missing or a frame fails; never leaves a partial
  `out`); CLI `fitos --user <name> timelapse --out PATH|- [--from YYYY-MM-DD] [--to YYYY-MM-DD]`;
  `make timelapse-remote U=<name> [FROM=…] [TO=…]`.

- [ ] **Step 1: Write the failing tests**

```python
def test_frames_one_per_day(db):
    # sessions on D and D + 2 → len(frames(db, D, D + 2)) == 3; frames(db, None, D + 2) starts at D

def test_frames_refuses_bad_ranges(db):
    # no workouts → ValueError; end before start → ValueError; 401 days → ValueError

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")

@needs_ffmpeg
def test_render_gif_writes_a_gif(tmp_path, db):
    out = timelapse.render_gif([timelapse.frame_svg(None, D, {"chest": 3})] * 2, tmp_path / "t.gif")
    assert out.read_bytes()[:6] == b"GIF89a"

def test_render_gif_leaves_nothing_on_failure(tmp_path, monkeypatch):
    # monkeypatch bodymap.rasterize → False: RuntimeError and not (tmp_path / "t.gif").exists()

@needs_ffmpeg
def test_cli_writes_the_file(tmp_path, db):
    # cli.main(["--user", TEST_USER, "timelapse", "--from", D, "--to", D, "--out", str(tmp_path / "x.gif")]) == 0
```

- [ ] **Step 2: Run and watch them fail** — `pytest -q tests/test_timelapse.py` → the new tests FAIL
  (`AttributeError: … has no attribute 'frames'`).

- [ ] **Step 3: Implement**: `frames` and `render_gif` (rasterize each SVG to `f%04d.png` in a
  `TemporaryDirectory`, repeat the last PNG `round(hold_last_s * fps)` times, then
  `ffmpeg -framerate <fps> -i f%04d.png -vf "split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse"
  -loop 0` into a temp file that is moved to `out` only on success); the CLI handler writes bytes to
  `sys.stdout.buffer` for `--out -` (messages to stderr) or to the file with mode 0600, and turns
  `ValueError`/`RuntimeError` into a one-line message and exit code 1; the make target:

```make
timelapse-remote: _remote ## Training timelapse GIF into ~/Downloads: make timelapse-remote U=me [FROM=YYYY-MM-DD] [TO=YYYY-MM-DD]
	@out="$(HOME)/Downloads/fitos-timelapse-$(U)-$$(date +%F).gif"; \
	$(REMOTE_EXEC) fitos timelapse --out - $(if $(FROM),--from $(FROM)) $(if $(TO),--to $(TO))' > "$$out" \
	  && echo "$$out" || { rm -f "$$out"; exit 1; }
```

- [ ] **Step 4: Run the whole suite and lint** — `make test`, `make lint` → all pass, `All checks passed!`

- [ ] **Step 5: Commit** `feat: training timelapse GIF (fitos timelapse, make timelapse-remote)`.
