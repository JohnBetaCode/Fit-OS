"""Body map figures: anatomical male/female outlines (front and back) with one region per muscle, painted with a
color per catalog muscle. The path data is vendored (static/vendor/body, MIT, see CREDITS.md)."""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from xml.sax.saxutils import quoteattr

from . import STATIC_DIR

log = logging.getLogger("fitos.bodymap")

# Literal colors for a picture outside the web page (librsvg has no CSS variables): same values as the page's
# --map-* theme (map_styles in _body_map.html), plus the background and the muscle outline.
MAP_COLORS: dict[str, str] = {
    "ready": "#3ddc97", "recovering": "#f5b942", "fatigued": "#ff6b6b", "none": "#4a525e", "sil": "#3b424d",
    "bg": "#0b1220", "stroke": "#080d16",
}

# Regions of the figures → catalog muscles (`primary_muscle` keys). A region with two muscles is painted with
# the one `rank` puts first (the most fatigued, or the least trained this week).
REGIONS: dict[str, list[str]] = {
    "chest": ["chest"], "deltoids": ["delts"], "biceps": ["biceps"], "triceps": ["triceps"],
    "forearm": ["forearms"], "abs": ["abs"], "obliques": ["abs"], "quadriceps": ["quads"],
    "hamstring": ["hamstrings"], "gluteal": ["glutes"], "calves": ["calves"], "tibialis": ["calves"],
    "trapezius": ["traps"], "upper-back": ["lats", "upper_back"], "lower-back": ["lower_back"],
    "adductors": ["hips"], "abductors": ["hips"],
}


@lru_cache
def _data() -> dict:
    return json.loads((STATIC_DIR / "vendor" / "body" / "body-paths.json").read_text(encoding="utf-8"))


def figures(sex: str | None, fills: dict[str, str], tips: dict[str, str], rank: dict[str, float]) -> list[dict]:
    """Front and back figures for `sex` ("female" or anything else = male), each region with its fill/tooltip."""
    data = _data()["female" if sex == "female" else "male"]
    out = []
    for side in ("front", "back"):
        fig = data[side]
        parts = []
        for p in fig["parts"]:
            muscles = REGIONS.get(p["slug"])
            if not muscles:
                parts.append({"paths": p["paths"], "muscles": [], "fill": None, "tip": ""})
                continue
            lead = max(muscles, key=lambda m: rank.get(m, 0.0))
            tip = " · ".join(tips.get(m, m) for m in dict.fromkeys(muscles))
            parts.append({"paths": p["paths"], "muscles": muscles, "fill": fills.get(lead), "tip": tip})
        out.append({"side": side, "viewBox": fig["viewBox"], "parts": parts})
    return out


def standalone_svg(figs: list[dict], width: int = 900, footer: str = "", footer_h: int = 0) -> str:
    """Front and back figures in one self-contained SVG (both share one 1448×1448 coordinate space), with
    literal colors, for rasterizing into a picture. `footer` is markup drawn in a band of `footer_h` units
    below the figures (y from 1448); without it there is no text."""
    c = MAP_COLORS
    h = 1448 + footer_h
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1448 {h}" width="{width}" '
           f'height="{round(width * h / 1448)}">',
           f'<rect x="0" y="0" width="1448" height="{h}" fill="{c["bg"]}"/>']
    for fig in figs:
        for p in fig["parts"]:
            if p["muscles"]:
                fill = p["fill"] or c["none"]
                style = f'fill={quoteattr(fill)} stroke="{c["stroke"]}" stroke-width="3" stroke-linejoin="round"'
            else:
                style = f'fill="{c["sil"]}"'
            out.extend(f"<path d={quoteattr(d)} {style}/>" for d in p["paths"])
    if footer:
        out.append(footer)
    out.append("</svg>")
    return "".join(out)


def rasterize(svg: str, out: Path, timeout_s: float = 30.0) -> bool:
    """SVG → PNG with ffmpeg's librsvg decoder (already in the image). False on any failure: the caller sends
    the text without the picture."""
    if shutil.which("ffmpeg") is None:
        return False
    out.parent.mkdir(parents=True, exist_ok=True)
    src = out.with_suffix(".svg")  # a file, not stdin: the svg demuxer probes a pipe unreliably
    try:
        src.write_text(svg, encoding="utf-8")
        res = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(src), "-frames:v", "1",
                              str(out)], capture_output=True, timeout=timeout_s, check=False)
    except (OSError, subprocess.TimeoutExpired):
        log.warning("body map rasterizing failed", exc_info=True)
        return False
    finally:
        src.unlink(missing_ok=True)
    if res.returncode != 0:
        log.warning("ffmpeg could not rasterize the body map: %s", res.stderr.decode(errors="replace")[:300])
        return False
    try:
        return out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    except OSError:
        return False
