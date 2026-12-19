"""Training timelapse: one body-map frame per day, each muscle lit by that day's hard sets (primary 1.0, each
secondary 0.5, as in recovery and the weekly bars). A function, not a screen: `fitos timelapse` writes a GIF."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..body.service import get_profile
from ..core.models import WorkoutSession
from ..core.timeutil import fmt_date, local_today
from ..i18n import _
from ..web import bodymap
from . import metrics, recovery

# One hue (blue), brighter with more sets; step 0 is the map's "untrained" grey. Checked as an ordinal ramp
# against MAP_COLORS["bg"] with the dataviz validator: monotone lightness, one hue, darkest step 3.2:1.
GLOW: tuple[str, ...] = (bodymap.MAP_COLORS["none"], "#1b64be", "#257de0", "#519ced", "#84b9f3", "#cce3fd")

MAX_DAYS = 400  # about a year of frames; longer asks for --from
FOOTER_H = 220  # caption band under the 1448×1448 figures, in the same units
_INK, _MUTED = "#e5e7eb", "#9aa4b2"  # text inks, never the glow colors
_FONT = 'font-family="DejaVu Sans, sans-serif"'


def _hard_sets(db: Session, start: date, end: date):
    for s, d in metrics._sets_between(db, start, end + timedelta(days=1)):
        if metrics._is_hard(s) and recovery._contribs(s):
            yield s, d


def day_sets(db: Session, start: date, end: date) -> dict[date, dict[str, float]]:
    """Hard sets per muscle for each day in [start, end]; days without any are absent."""
    out: dict[date, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for s, d in _hard_sets(db, start, end):
        for muscle, w in recovery._contribs(s):
            out[d][muscle] += w
    return {d: dict(v) for d, v in out.items()}


def hard_set_counts(db: Session, start: date, end: date) -> dict[date, int]:
    """How many hard sets were done each day in [start, end] (each set once, whatever muscles it works)."""
    out: dict[date, int] = defaultdict(int)
    for _s, d in _hard_sets(db, start, end):
        out[d] += 1
    return dict(out)


def level(sets: float) -> int:
    """0 → untrained; (0, 2], (2, 4], (4, 6], (6, 8) → 1–4; 8 or more → 5."""
    if sets <= 0:
        return 0
    for lvl, top in ((1, 2), (2, 4), (3, 6)):
        if sets <= top:
            return lvl
    return 4 if sets < 8 else 5


def _footer(day: date, total: int) -> str:
    y0 = 1448
    label = escape(f"{fmt_date(day)} {day.year}")
    count = escape(_("{n} series duras", n=total))
    parts = [  # text first: the figures are everything before the first <text>
        f'<text x="80" y="{y0 + 95}" {_FONT} font-size="78" font-weight="bold" fill="{_INK}">{label}</text>',
        f'<text x="1368" y="{y0 + 95}" {_FONT} font-size="64" text-anchor="end" fill="{_INK}">{count}</text>',
        f'<text x="80" y="{y0 + 180}" {_FONT} font-size="48" fill="{_MUTED}">0</text>',
    ]
    x, w, gap = 130, 90, 12
    for color in GLOW:
        parts.append(f'<rect x="{x}" y="{y0 + 140}" width="{w}" height="48" rx="8" fill="{color}"/>')
        x += w + gap
    parts.append(f'<text x="{x + 8}" y="{y0 + 180}" {_FONT} font-size="48" fill="{_MUTED}">8+</text>')
    return "".join(parts)


def frame_svg(sex: str | None, day: date, sets: dict[str, float], total: int = 0) -> str:
    """One frame: the body map lit by `sets` (hard sets per muscle that day), the date and the day's count."""
    fills = {m: GLOW[level(v)] for m, v in sets.items() if level(v)}
    figs = bodymap.figures(sex, fills, {}, sets)
    return bodymap.standalone_svg(figs, width=600, footer=_footer(day, total), footer_h=FOOTER_H)


def frames(db: Session, start: date | None, end: date | None) -> list[str]:
    """One SVG frame per day from `start` (default: the first workout) to `end` (default: today), rest days
    included. ValueError with a readable message when there is nothing to show or the range is wrong."""
    first = db.scalar(select(func.min(WorkoutSession.date)))
    if first is None:
        raise ValueError(_("Todavía no hay entrenos registrados."))
    start, end = start or first, end or local_today()
    if end < start:
        raise ValueError(_("La fecha final es anterior a la inicial."))
    days = (end - start).days + 1
    if days > MAX_DAYS:
        raise ValueError(_("Son {n} días y el máximo es {max}: acorta el rango con --from.", n=days, max=MAX_DAYS))
    sets, counts, sex = day_sets(db, start, end), hard_set_counts(db, start, end), get_profile(db).sex
    return [frame_svg(sex, d, sets.get(d, {}), counts.get(d, 0))
            for d in (start + timedelta(days=i) for i in range(days))]


def render_gif(svgs: list[str], out: Path, fps: int = 4, hold_last_s: float = 2.0) -> Path:
    """The frames as a looping GIF at `out` (mode 0600). RuntimeError when ffmpeg is missing or a frame fails;
    `out` is only written once the whole GIF exists, so a failure never leaves half a file there."""
    if not svgs:
        raise ValueError(_("Todavía no hay entrenos registrados."))
    if shutil.which("ffmpeg") is None:
        raise RuntimeError(_("ffmpeg no está instalado."))
    out = Path(out)
    with tempfile.TemporaryDirectory(prefix="fitos-timelapse-") as tmp:
        d = Path(tmp)
        for i, svg in enumerate(svgs):
            if not bodymap.rasterize(svg, d / f"f{i:04d}.png"):
                raise RuntimeError(_("No se pudo dibujar el cuadro {n}.", n=i + 1))
        last = d / f"f{len(svgs) - 1:04d}.png"
        for j in range(round(hold_last_s * fps)):  # hold the last day on screen
            shutil.copyfile(last, d / f"f{len(svgs) + j:04d}.png")
        gif, pal, frames_in = d / "timelapse.gif", d / "palette.png", str(d / "f%04d.png")
        # two passes (palette, then GIF): one pass with split buffers every frame, ~300 MB at 120 frames,
        # and the container shares a 384 MB limit with the running app
        cmds = (["-framerate", str(fps), "-i", frames_in, "-vf", "palettegen=stats_mode=diff", str(pal)],
                ["-framerate", str(fps), "-i", frames_in, "-i", str(pal), "-lavfi", "paletteuse", "-loop", "0",
                 str(gif)])
        for cmd in cmds:
            try:
                res = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *cmd], capture_output=True,
                                     timeout=600, check=False)
            except (OSError, subprocess.TimeoutExpired) as e:
                raise RuntimeError(_("ffmpeg no pudo armar el GIF.")) from e
            if res.returncode != 0:
                raise RuntimeError(_("ffmpeg no pudo armar el GIF."))
        if not gif.is_file():
            raise RuntimeError(_("ffmpeg no pudo armar el GIF."))
        out.parent.mkdir(parents=True, exist_ok=True)
        part = out.with_name(f".{out.name}.part")
        try:
            with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
                f.write(gif.read_bytes())  # health data: never readable by others, not even for a moment
            os.replace(part, out)
        finally:
            part.unlink(missing_ok=True)
    return out
