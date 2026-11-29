"""Photos of the body (progress) and of meals: stored as files under `$DATA_DIR/users/<name>/photos/<year>/`
(mode 600), indexed in `progress_photos` with their kind, pose and a coach's analysis. They come from WhatsApp (an
image sent to the group: a meal when its caption says so) or from the Progress tab."""

from __future__ import annotations

import secrets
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
KINDS = ("body", "meal")
POSES = ("front", "side", "back")
MAX_ANALYSIS = 4000
# caption words (accent-free, lower case) that mark a meal or a body pose
MEAL_WORDS = {"comida", "almuerzo", "desayuno", "cena", "merienda", "onces", "snack", "plato", "meal", "lunch",
              "breakfast", "dinner", "food"}
POSE_WORDS = {"frente": "front", "frontal": "front", "front": "front", "perfil": "side", "lado": "side",
              "lateral": "side", "side": "side", "espalda": "back", "back": "back"}


def caption_kind(words: str) -> tuple[str, str | None]:
    """(kind, pose) from a normalized caption: any meal word makes it a meal; a pose word sets the pose."""
    tokens = set(words.split())
    if tokens & MEAL_WORDS:
        return "meal", None
    return "body", next((POSE_WORDS[t] for t in words.split() if t in POSE_WORDS), None)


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


def delete(db: Session, ph: ProgressPhoto) -> None:
    f = file_of(ph)
    if f:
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


def count_since(db: Session, since: date, kind: str | None = None) -> int:
    q = select(ProgressPhoto.id).where(ProgressPhoto.taken_on >= since)
    if kind:
        q = q.where(ProgressPhoto.kind == kind)
    return len(db.scalars(q).all())
