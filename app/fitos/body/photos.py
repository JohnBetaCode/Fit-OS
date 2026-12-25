"""Photos of the body (progress) and of meals: stored as files under `$DATA_DIR/users/<name>/photos/<year>/`
(mode 600), indexed in `progress_photos` with their kind, pose and a coach's analysis. They come from WhatsApp (an
image sent to the group: a meal when its caption says so) or from the Progress tab."""

from __future__ import annotations

import logging
import re
import secrets
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core import tenancy
from ..core.models import AuditLog, ProgressPhoto
from ..core.timeutil import local_today, utcnow
from ..i18n import _

MAX_BYTES = 15 * 1024 * 1024
EXT = {"image/jpeg": "jpg", "image/jpg": "jpg", "image/png": "png", "image/webp": "webp", "image/heic": "heic"}
KINDS = ("body", "meal", "inbox")  # inbox: a WhatsApp picture the coach has not filed yet
POSES = ("front", "side", "back")
MAX_ANALYSIS = 4000
# caption words (accent-free, lower case) that mark a meal or a body pose
MEAL_WORDS = {"comida", "almuerzo", "desayuno", "cena", "merienda", "onces", "snack", "plato", "meal", "lunch",
              "breakfast", "dinner", "food"}
POSE_WORDS = {"frente": "front", "frontal": "front", "front": "front", "perfil": "side", "lado": "side",
              "lateral": "side", "side": "side", "espalda": "back", "back": "back"}
# captions that mark a progress photo; such a picture never goes to the coach (it stays on the server)
PHOTO_WORDS = {"progreso", "foto", "fotos", "foto progreso", "progress", "photo", "progress photo", "check in",
               "checkin"}
PROGRESS_WORDS = {"progreso", "progress"}
LLM_MAX_EDGE = 1568  # Claude's recommended longest side; bigger pictures cost tokens and get downscaled anyway
log = logging.getLogger("fitos.photos")


def caption_kind(words: str) -> tuple[str, str | None]:
    """(kind, pose) from a normalized caption: any meal word makes it a meal; a pose word sets the pose."""
    tokens = set(words.split())
    if tokens & MEAL_WORDS:
        return "meal", None
    return "body", next((POSE_WORDS[t] for t in words.split() if t in POSE_WORDS), None)


def clean_words(words: str) -> str:
    """A normalized caption without punctuation ("¡Progreso!" → "progreso", "check-in" → "check in")."""
    return " ".join(re.findall(r"\w+", words))


def stays_local(words: str) -> bool:
    """Whether a picture with this normalized caption is a progress photo the person marked as such: it then
    stays on the server and never reaches the coach (a progress word anywhere, only pose words, or exactly a
    photo word). Anything else, a bare picture included, may go to the coach."""
    words = clean_words(words)
    tokens = words.split()
    return (words in PHOTO_WORDS or bool(set(tokens) & PROGRESS_WORDS)
            or bool(tokens) and all(t in POSE_WORDS for t in tokens))


def photos_dir() -> Path:
    """The current person's photos: `$DATA_DIR/users/<name>/photos/`."""
    return tenancy.user_dir() / "photos"


def save(db: Session, data: bytes, mimetype: str, *, taken_on: date | None = None, note: str | None = None,
         source: str = "web", wa_id: str | None = None, kind: str = "body", pose: str | None = None) -> ProgressPhoto:
    mimetype = (mimetype or "").split(";")[0].strip().lower()
    if mimetype not in EXT:
        raise ValueError(_("Solo fotos (JPG, PNG, WebP o HEIC)"))
    if kind not in KINDS or (pose is not None and pose not in POSES):
        raise ValueError(_("Tipo de foto no válido"))
    if not data or len(data) > MAX_BYTES:
        raise ValueError(_("La foto pesa más de 15 MB"))
    on = taken_on or local_today()
    rel = Path(str(on.year)) / f"{on.isoformat()}_{secrets.token_hex(4)}.{EXT[mimetype]}"
    path = photos_dir() / rel
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_bytes(data)
    path.chmod(0o600)
    ph = ProgressPhoto(taken_on=on, path=str(rel), mimetype=mimetype, size_bytes=len(data),
                       note=(note or "").strip()[:500] or None, source=source, wa_id=wa_id, kind=kind,
                       pose=pose if kind == "body" else None)
    db.add(ph)
    db.flush()
    return ph


def file_of(ph: ProgressPhoto) -> Path | None:
    p = (photos_dir() / ph.path).resolve()
    root = photos_dir().resolve()
    return p if p.is_file() and root in p.parents else None


def _llm_path(f: Path) -> Path:
    return f.with_name(f"{f.stem}.llm.jpg")


def _failed_path(f: Path) -> Path:
    return f.with_name(f"{f.stem}.llm.failed")


def _mark_failed(failed: Path) -> None:
    try:
        failed.touch()
    except OSError:
        log.warning("could not remember a failed JPEG copy (%s)", failed.name)


def llm_jpeg(ph: ProgressPhoto, timeout_s: float = 30.0) -> bytes | None:
    """The picture as Claude gets it: a JPEG with the long edge at most LLM_MAX_EDGE, made once and kept next to
    the original (mode 600) so every resend of a conversation carries the same bytes. None when the original is
    gone, ffmpeg is missing or can't read it; a failed conversion is remembered (a marker file) and never retried,
    so a resend never turns the placeholder into a picture."""
    f = file_of(ph)
    if f is None:
        return None
    out = _llm_path(f)
    if out.is_file():
        return out.read_bytes()
    failed = _failed_path(f)
    if failed.exists() or shutil.which("ffmpeg") is None:
        return None
    tmp = out.with_suffix(".part.jpg")
    scale = f"scale='min({LLM_MAX_EDGE},iw)':'min({LLM_MAX_EDGE},ih)':force_original_aspect_ratio=decrease"
    try:
        res = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(f), "-vf", scale,
                              "-frames:v", "1", "-q:v", "3", str(tmp)], capture_output=True, timeout=timeout_s,
                             check=False)
        if res.returncode != 0 or not tmp.is_file():  # ffmpeg can't read it: it never will
            log.warning("could not make the JPEG copy of photo %s", ph.id)
            _mark_failed(failed)
            return None
        tmp.chmod(0o600)
        tmp.replace(out)
    except (OSError, subprocess.TimeoutExpired):  # transient (slow, busy disk): tried again next time
        log.warning("could not make the JPEG copy of photo %s", ph.id, exc_info=True)
        return None
    finally:
        tmp.unlink(missing_ok=True)
    return out.read_bytes()


def delete(db: Session, ph: ProgressPhoto) -> None:
    f = file_of(ph)
    if f:
        _llm_path(f).unlink(missing_ok=True)
        _failed_path(f).unlink(missing_ok=True)
        f.unlink()
    db.add(AuditLog(actor="user", tool="delete_photo", entity="progress_photo", entity_id=str(ph.id),
                    before={"taken_on": ph.taken_on.isoformat(), "path": ph.path}))
    db.delete(ph)


def update(db: Session, ph: ProgressPhoto, *, kind: str | None = None, pose: str | None = None,
           analysis: str | None = None) -> ProgressPhoto:
    """Change a photo's kind or pose ("" clears the pose), or store its analysis ("" clears it)."""
    before = {"kind": ph.kind, "pose": ph.pose, "analysis": bool(ph.analysis)}
    if kind is not None:
        if kind not in KINDS:
            raise ValueError(_("Tipo de foto no válido"))
        ph.kind = kind
        if kind == "meal":
            ph.pose = None
    if pose is not None:
        if pose and (pose not in POSES or ph.kind != "body"):
            raise ValueError(_("Tipo de foto no válido"))
        ph.pose = pose or None
    if analysis is not None:
        text = analysis.strip()[:MAX_ANALYSIS]
        ph.analysis, ph.analyzed_at = (text, utcnow()) if text else (None, None)
    db.add(AuditLog(actor="user", tool="update_photo", entity="progress_photo", entity_id=str(ph.id),
                    before=before))
    return ph


def by_date(db: Session, kind: str | None = None) -> list[tuple[date, list[ProgressPhoto]]]:
    """Newest day first; only one kind when given."""
    q = select(ProgressPhoto).order_by(ProgressPhoto.taken_on.desc(), ProgressPhoto.id)
    if kind:
        q = q.where(ProgressPhoto.kind == kind)
    groups: dict[date, list[ProgressPhoto]] = {}
    for ph in db.scalars(q):
        groups.setdefault(ph.taken_on, []).append(ph)
    return list(groups.items())


# A meal's analysis, as the coach writes it (CLI `fitos photos set --analysis`): a first line with the score, then
# "Key: text" lines. "Nota: 6/10 · desayuno" / "Score: 8/10 · lunch"; "Estimado:" / "Estimate:" carries kcal,
# protein, carbs and fat. Free text without a score still shows, as one line.
_SCORE = re.compile(r"^\s*(?:nota|score|calificaci[oó]n)\s*:\s*(\d+(?:[.,]\d+)?)\s*/\s*10\s*(?:[·\-–:]\s*(.+))?$", re.I)
_KCAL = re.compile(r"(\d+)\s*kcal", re.I)
_PROTEIN = re.compile(r"prote[ií]na?\s*~?\s*(\d+)\s*g", re.I)
_CARBS = re.compile(r"\b(?:carbohidratos?|carbohydrates?|carbs?)\s*~?\s*(\d+)\s*g", re.I)
_FAT = re.compile(r"\b(?:grasas?|fat)\s*~?\s*(\d+)\s*g", re.I)
_ESTIMATE = re.compile(r"^\s*(?:estimado|estimate)\s*:", re.I)
_NUMBERS = (("kcal", _KCAL), ("protein_g", _PROTEIN), ("carbs_g", _CARBS), ("fat_g", _FAT))
_LINE = re.compile(r"^\s*([A-Za-zÁÉÍÓÚáéíóúñÑ ]{2,20}):\s*(.+)$")


@dataclass
class MealCard:
    score: float | None = None
    label: str | None = None
    kcal: int | None = None
    protein_g: int | None = None
    carbs_g: int | None = None
    fat_g: int | None = None
    lines: list[tuple[str, str]] = field(default_factory=list)

    @property
    def dish(self) -> str | None:
        """What was on the plate, from the "Plato:" / "Dish:" line."""
        return next((v.rstrip(" .") for k, v in self.lines if k.lower() in ("plato", "dish", "plate")), None) or None


def meal_card(analysis: str | None) -> MealCard | None:
    """The score, meal name, kcal, protein, carbs, fat and the detail lines of a meal's analysis (None without one)."""
    if not analysis or not analysis.strip():
        return None
    card = MealCard()
    for raw in analysis.strip().splitlines():
        if not raw.strip():
            continue
        m = _SCORE.match(raw)
        if m and card.score is None and not card.lines:
            card.score = float(m.group(1).replace(",", "."))
            card.label = (m.group(2) or "").strip() or None
            continue
        kv = _LINE.match(raw)
        card.lines.append((kv.group(1).strip(), kv.group(2).strip()) if kv else ("", raw.strip()))
    # the numbers come from the estimate line when there is one: the plate line names grams of foods
    # ("yogur sin grasa 200 g") that are not the meal's macros; free text without it is read as a whole
    lines = [r for r in analysis.splitlines() if _ESTIMATE.match(r)] or analysis.splitlines()
    for attr, rx in _NUMBERS:
        hit = next((m for r in lines if (m := rx.search(r))), None)
        setattr(card, attr, int(hit.group(1)) if hit else None)
    return card


def format_estimate(*, score: float, label: str, dish: str, kcal: int, protein_g: int, carbs_g: int, fat_g: int,
                    good: str, improve: str) -> str:
    """A meal's analysis in the format `meal_card` reads (labels in the person's language)."""
    def one(t: str) -> str:  # one line each: a line break could make meal_card read another number
        return " ".join(str(t).split())

    lines = [_("Nota: {score}/10 · {label}", score=f"{round(float(score), 1):g}", label=one(label)),
             _("Plato: {dish}", dish=one(dish)),
             _("Estimado: ~{kcal} kcal · proteína ~{protein} g · carbohidrato ~{carbs} g · grasa ~{fat} g.",
               kcal=kcal, protein=protein_g, carbs=carbs_g, fat=fat_g)]
    if one(good):
        lines.append(_("Bien: {text}", text=one(good)))
    if one(improve):
        lines.append(_("Mejora: {text}", text=one(improve)))
    return "\n".join(lines)


def day_score(cards: list[MealCard | None]) -> float | None:
    scores = [c.score for c in cards if c and c.score is not None]
    return round(sum(scores) / len(scores), 1) if scores else None


def count_since(db: Session, since: date, kind: str | None = None) -> int:
    q = select(ProgressPhoto.id).where(ProgressPhoto.taken_on >= since)
    if kind:
        q = q.where(ProgressPhoto.kind == kind)
    return len(db.scalars(q).all())
