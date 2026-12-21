"""Pictures to the WhatsApp coach: photos it can file, meal estimates Nutrition reads, images resent identically."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from fitos.body import photos
from fitos.core.settings import get_settings

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 2000  # synthetic: a JPEG header, not a decodable picture

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


@pytest.fixture(autouse=True)
def data_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    return tmp_path


def _png(w: int, h: int) -> bytes:
    """A synthetic picture (a flat colour) made by ffmpeg."""
    return subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=c=0x336699:s={w}x{h}",
                           "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"],
                          capture_output=True, check=True).stdout


def _jpeg_size(b: bytes) -> tuple[int, int]:
    """(width, height) from a JPEG's SOF marker."""
    i = 2
    while i < len(b):
        marker, length = b[i + 1], int.from_bytes(b[i + 2:i + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2):
            return int.from_bytes(b[i + 7:i + 9], "big"), int.from_bytes(b[i + 5:i + 7], "big")
        i += 2 + length
    raise ValueError("no SOF marker")


# ── Task 1: photos ──────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("caption", "local"), [
    ("progreso", True), ("progreso semana 3", True), ("frente", True), ("perfil espalda", True),
    ("foto", True), ("progress photo", True), ("", False), ("comida", False),
    ("maquina de espalda 40 kg", False), ("foto de esta maquina", False), ("que es esto", False)])
def test_what_stays_local(caption, local):
    assert photos.stays_local(caption) is local


def test_estimate_round_trips_through_the_meal_card():
    text = photos.format_estimate(score=7, label="almuerzo", dish="Cerdo con garbanzos", kcal=865, protein_g=71,
                                  carbs_g=58, fat_g=41, good="Mucha proteína.", improve="Medio aguacate basta.")
    card = photos.meal_card(text)
    assert (card.score, card.kcal, card.protein_g, card.carbs_g, card.fat_g) == (7, 865, 71, 58, 41)
    assert text.splitlines()[0] == "Nota: 7/10 · almuerzo"


def test_estimate_in_english_still_reads(monkeypatch):
    from fitos.i18n import set_lang

    set_lang("en")
    text = photos.format_estimate(score=6.5, label="lunch", dish="Rice", kcal=500, protein_g=20, carbs_g=80,
                                  fat_g=10, good="Fine.", improve="More protein.")
    card = photos.meal_card(text)
    assert text.splitlines()[0] == "Score: 6.5/10 · lunch"
    assert (card.score, card.kcal, card.protein_g, card.carbs_g, card.fat_g) == (6.5, 500, 20, 80, 10)


def test_inbox_photos_stay_out_of_the_galleries(db):
    ph = photos.save(db, JPEG, "image/jpeg", source="wa", kind="inbox")
    assert photos.by_date(db, "body") == [] and photos.by_date(db, "meal") == []
    photos.update(db, ph, kind="meal")
    assert photos.by_date(db, "meal")[0][1] == [ph]


@needs_ffmpeg
def test_llm_copy_is_a_small_jpeg_made_once(db):
    ph = photos.save(db, _png(3000, 2000), "image/png", kind="inbox")
    a, b = photos.llm_jpeg(ph), photos.llm_jpeg(ph)
    assert a == b and a[:3] == b"\xff\xd8\xff" and max(_jpeg_size(a)) <= 1568
    copies = list(photos.photos_dir().rglob("*.llm.jpg"))
    assert len(copies) == 1 and (copies[0].stat().st_mode & 0o777) == 0o600
    photos.delete(db, ph)
    assert not any(photos.photos_dir().rglob("*.llm.jpg"))


def test_llm_copy_is_none_without_ffmpeg(db, monkeypatch):
    monkeypatch.setattr(photos.shutil, "which", lambda _n: None)
    assert photos.llm_jpeg(photos.save(db, JPEG, "image/jpeg", kind="inbox")) is None


def test_a_failed_llm_copy_stays_failed(db, monkeypatch):
    """Resending a conversation must carry the same thing every time: a picture ffmpeg couldn't read stays a
    text placeholder instead of turning into an image on a later resend."""
    monkeypatch.setattr(photos.shutil, "which", lambda _n: "/usr/bin/ffmpeg")
    ph = photos.save(db, JPEG, "image/jpeg", kind="inbox")
    runs = []

    def ffmpeg(cmd, **_kw):
        runs.append(cmd)
        if len(runs) > 1:  # it would work now
            Path(cmd[-1]).write_bytes(JPEG)
            return subprocess.CompletedProcess(cmd, 0)
        return subprocess.CompletedProcess(cmd, 1)

    monkeypatch.setattr(photos.subprocess, "run", ffmpeg)
    assert photos.llm_jpeg(ph) is None and photos.llm_jpeg(ph) is None and len(runs) == 1
    photos.delete(db, ph)
    assert not [f for f in photos.photos_dir().rglob("*") if f.is_file()]


def test_a_slow_llm_copy_is_tried_again_and_a_marker_error_isnt_fatal(db, monkeypatch):
    """A timeout is transient (the warm-up runs before the picture is ever sent): not remembered as failed. And a
    marker that can't be written (disk full) still gives None, not an exception."""
    monkeypatch.setattr(photos.shutil, "which", lambda _n: "/usr/bin/ffmpeg")
    ph = photos.save(db, JPEG, "image/jpeg", kind="inbox")
    runs = []

    def slow(cmd, **_kw):
        runs.append(cmd)
        raise subprocess.TimeoutExpired(cmd, 30)

    monkeypatch.setattr(photos.subprocess, "run", slow)
    assert photos.llm_jpeg(ph) is None and photos.llm_jpeg(ph) is None and len(runs) == 2

    def broken(cmd, **_kw):
        return subprocess.CompletedProcess(cmd, 1)

    def full(self, *a, **k):
        raise OSError("No space left on device")

    monkeypatch.setattr(photos.subprocess, "run", broken)
    monkeypatch.setattr(Path, "touch", full)
    assert photos.llm_jpeg(ph) is None


# ── Task 2: coach tools ─────────────────────────────────────────────────────────────────────────────────────

from datetime import timedelta  # noqa: E402

from test_coach_tools import _live  # noqa: E402
from test_days import world  # noqa: E402, F401 (fixture)

from fitos.coach import tools  # noqa: E402
from fitos.core.timeutil import local_today  # noqa: E402

MEAL = {"day": None, "score": 7, "label": "almuerzo", "dish": "Arroz con pollo", "kcal": 700, "protein_g": 45,
        "carbs_g": 80, "fat_g": 20, "good": "Proteína.", "improve": "Más verdura."}


def test_meal_estimate_files_writes_and_counts(db):
    ph = photos.save(db, JPEG, "image/jpeg", kind="inbox")
    out = tools.run(db, "set_meal_estimate", {**MEAL, "photo_id": ph.id})
    assert ph.kind == "meal" and photos.meal_card(ph.analysis).kcal == 700
    assert out["day"] == local_today().isoformat() and out["analysis"] == ph.analysis
    assert out["day_totals"]["kcal"] == 700 and out["day_totals"]["meals"] == 1
    again = tools.run(db, "set_meal_estimate", {**MEAL, "photo_id": ph.id, "kcal": 900})  # a correction
    assert again["day_totals"]["kcal"] == 900 and again["day_totals"]["meals"] == 1


def test_meal_estimate_can_move_to_yesterday(db):
    ph = photos.save(db, JPEG, "image/jpeg", kind="inbox")
    yday = local_today() - timedelta(days=1)
    out = tools.run(db, "set_meal_estimate", {**MEAL, "photo_id": ph.id, "day": yday.isoformat()})
    assert ph.taken_on == yday and out["day"] == yday.isoformat() and out["day_totals"]["kcal"] == 700


@pytest.mark.parametrize("bad", [{"kcal": -1}, {"kcal": 9000}, {"protein_g": 900}, {"score": 11},
                                 {"photo_id": 999}, {"day": "tomorrow"}, {"day": "long-ago"}, {"dish": "x" * 400}])
def test_meal_estimate_refuses_bad_values(db, bad):
    ph = photos.save(db, JPEG, "image/jpeg", kind="inbox")
    when = {"tomorrow": local_today() + timedelta(days=1), "long-ago": local_today() - timedelta(days=8)}
    if bad.get("day") in when:
        bad = {"day": when[bad["day"]].isoformat()}
    with pytest.raises(tools.ToolError):
        tools.run(db, "set_meal_estimate", {**MEAL, "photo_id": ph.id, **bad})
    assert ph.kind == "inbox" and ph.analysis is None


def test_file_photo_and_get_meals(db):
    body_ph = photos.save(db, JPEG, "image/jpeg", kind="inbox")
    meal_ph = photos.save(db, JPEG, "image/jpeg", kind="inbox")
    tools.run(db, "file_photo", {"photo_id": body_ph.id, "kind": "body", "pose": "front", "note": None})
    assert (body_ph.kind, body_ph.pose) == ("body", "front")
    tools.run(db, "set_meal_estimate", {**MEAL, "photo_id": meal_ph.id})
    out = tools.run(db, "get_meals", {"day": None})
    assert [m["photo_id"] for m in out["meals"]] == [meal_ph.id] and out["day_totals"]["kcal"] == 700
    with pytest.raises(tools.ToolError):
        tools.run(db, "file_photo", {"photo_id": meal_ph.id, "kind": "selfie", "pose": None, "note": None})


def test_add_exercise_takes_a_target_weight(world, db):  # noqa: F811
    plan, _ws = _live(db)
    out = tools.run(db, "add_exercise", {"exercise_id": "crunch", "weight_kg": 40})
    added = [i for i in plan.items if i.exercise_id == "crunch"][0]
    assert added.target_weight_kg == 40 and "40" in out["summary"]
    for bad in (-1, 600):
        with pytest.raises(tools.ToolError):
            tools.run(db, "add_exercise", {"exercise_id": "db_curl", "weight_kg": bad})


# ── Task 3: a coach turn that sees a picture ────────────────────────────────────────────────────────────────

import json  # noqa: E402

from sqlalchemy import select  # noqa: E402

from fitos.coach import agent  # noqa: E402
from fitos.coach import llm as llm_mod  # noqa: E402
from fitos.core.db import session_scope  # noqa: E402
from fitos.core.models import ChatMessage, ProgressPhoto  # noqa: E402

LLM_COPY = b"\xff\xd8\xff\xe0" + b"1" * 500  # what llm_jpeg hands back in these tests (synthetic)


@pytest.fixture
def fake_llm(monkeypatch):
    monkeypatch.setattr(get_settings(), "llm_mode", "fake")
    fake = llm_mod.FakeLLM()
    llm_mod.set_llm(fake)
    yield fake
    llm_mod.set_llm(None)


@pytest.fixture
def db_photo(world, monkeypatch):  # noqa: F811 (the fixture imported above)
    monkeypatch.setattr(photos, "llm_jpeg", lambda ph, timeout_s=30.0: LLM_COPY)
    with session_scope() as db:
        ph = photos.save(db, JPEG, "image/jpeg", kind="inbox")
        db.flush()
        db.expunge(ph)
    return ph


def _images(call: dict) -> list[dict]:
    return [b for m in call["messages"] if m["role"] == "user" and isinstance(m["content"], list)
            for b in m["content"] if b.get("type") == "image"]


async def test_the_coach_sees_the_picture(fake_llm, db_photo):
    reply, failed = await agent.coach_turn("", photo_ids=[db_photo.id])
    sent = fake_llm.calls[-1]["messages"]
    (img,) = _images(fake_llm.calls[-1])
    assert img["source"]["type"] == "base64" and img["source"]["media_type"] == "image/jpeg"
    assert img["source"]["data"] and f"#{db_photo.id}" in json.dumps(sent) and not failed and reply
    with session_scope() as db:
        row = db.scalars(select(ChatMessage).where(ChatMessage.role == "user").order_by(ChatMessage.id)).first()
        assert row.visible_text == "📷"
        assert row.content[0] == {"type": "image", "source": {"type": "fitos_photo", "photo_id": db_photo.id}}


async def test_a_web_conversation_carries_a_limited_number_of_pictures(fake_llm, db_photo, monkeypatch):
    """Every turn resends the conversation's pictures: past the cap a picture is kept as text, so the request
    never grows past the API's size limit and the history already sent never changes."""
    from fitos.core.models import ChatThread
    from fitos.core.timeutil import local_today

    monkeypatch.setattr(agent, "MAX_PICTURES", 2)
    with session_scope() as db:
        t = ChatThread(channel="web", day=local_today(), title="x")
        db.add(t)
        db.flush()
        tid = t.id
    for _ in range(3):
        await agent.coach_turn("", channel="web", thread_id=tid, photo_ids=[db_photo.id])
    assert len(_images(fake_llm.calls[-1])) == 2
    with session_scope() as db:
        last = db.scalars(select(ChatMessage).where(ChatMessage.role == "user").order_by(ChatMessage.id.desc())).first()
        assert not any(agent._is_photo_ref(b) for b in last.content)
        assert f"#{db_photo.id}" in last.content[0]["text"]


async def test_a_caption_rides_with_the_picture(fake_llm, db_photo):
    await agent.coach_turn("agrégame esta máquina con 40 kg", photo_ids=[db_photo.id])
    with session_scope() as db:
        row = db.scalars(select(ChatMessage).where(ChatMessage.role == "user").order_by(ChatMessage.id)).first()
        assert row.visible_text == "📷 agrégame esta máquina con 40 kg"
        assert row.content[1]["text"] == f"[foto #{db_photo.id}] agrégame esta máquina con 40 kg"


async def test_a_later_turn_resends_the_same_bytes(fake_llm, db_photo):
    await agent.coach_turn("", photo_ids=[db_photo.id])
    await agent.coach_turn("¿y?")
    assert _images(fake_llm.calls[0]) == _images(fake_llm.calls[1])


async def test_a_missing_picture_becomes_text(fake_llm, db_photo, monkeypatch):
    monkeypatch.setattr(photos, "llm_jpeg", lambda ph, timeout_s=30.0: None)
    await agent.coach_turn("", photo_ids=[db_photo.id])
    assert not _images(fake_llm.calls[-1])
    assert f"(no pude abrir la imagen #{db_photo.id})" in json.dumps(fake_llm.calls[-1]["messages"],
                                                                     ensure_ascii=False)
    with session_scope() as db:
        photos.delete(db, db.get(ProgressPhoto, db_photo.id))
    await agent.coach_turn("¿y?")
    assert f"(imagen #{db_photo.id} borrada)" in json.dumps(fake_llm.calls[-1]["messages"], ensure_ascii=False)


async def test_a_failed_call_is_reported(fake_llm, db_photo, monkeypatch):
    async def boom(purpose, **kw):
        raise RuntimeError("down")

    monkeypatch.setattr(fake_llm, "chat", boom)
    reply, failed = await agent.coach_turn("", photo_ids=[db_photo.id])
    assert failed and reply
    with session_scope() as db:
        roles = [m.role for m in db.scalars(select(ChatMessage).order_by(ChatMessage.seq))]
    assert roles == ["user", "system", "assistant"]  # a mid-thread system message is followed by the assistant


async def test_unavailable_coach_is_none_and_not_failed(db_photo, monkeypatch):
    monkeypatch.setattr(llm_mod, "available", lambda: False)
    assert await agent.coach_turn("", photo_ids=[db_photo.id]) == (None, False)


async def test_a_refusal_closes_the_turn(fake_llm, db_photo):
    fake_llm.script.append(llm_mod.fake_message([], stop_reason="refusal"))
    reply, failed = await agent.coach_turn("", photo_ids=[db_photo.id])
    assert failed and reply
    with session_scope() as db:
        roles = [m.role for m in db.scalars(select(ChatMessage).order_by(ChatMessage.seq))]
    assert roles == ["user", "system", "assistant"]


# ── Task 4: WhatsApp pictures go to the coach ───────────────────────────────────────────────────────────────

from fitos.core.models import WaMessage  # noqa: E402
from fitos.wa import outbox  # noqa: E402
from fitos.wa.router import handle_incoming  # noqa: E402

URL = "http://localhost:3000/api/files/default/P1.jpeg"


async def _picture(fake_wa, caption: str, wa_id: str = "P1") -> None:
    fake_wa.files[URL] = (JPEG, "image/jpeg")
    with session_scope() as db:
        m = WaMessage(direction="in", chat_id="g", status="received", body=caption, kind="media",
                      media={"url": URL, "mimetype": "image/jpeg"}, wa_id=wa_id)
        db.add(m)
        db.flush()
        mid = m.id
    await handle_incoming(mid)
    await outbox.drain_once()


def _rows() -> list[tuple[str, str | None, str | None]]:
    with session_scope() as db:
        return [(r.kind, r.pose, r.note) for r in db.scalars(select(ProgressPhoto).order_by(ProgressPhoto.id))]


@pytest.mark.usefixtures("world")
async def test_a_picture_goes_to_the_coach_and_becomes_a_meal(fake_wa, fake_llm, monkeypatch):
    monkeypatch.setattr(photos, "llm_jpeg", lambda ph, timeout_s=30.0: LLM_COPY)
    fake_llm.script = [
        llm_mod.fake_message([llm_mod.fake_tool_use("t1", "set_meal_estimate", {**MEAL, "photo_id": 1})]),
        llm_mod.fake_message([llm_mod.fake_text("Arroz con pollo: ~700 kcal. Vas 700 de 2100.")])]
    await _picture(fake_wa, "")
    assert len(_images(fake_llm.calls[0])) == 1
    assert _rows() == [("meal", None, None)]
    with session_scope() as db:
        assert photos.meal_card(db.get(ProgressPhoto, 1).analysis).kcal == 700
    assert fake_wa.sent[-1].text == "Arroz con pollo: ~700 kcal. Vas 700 de 2100."


@pytest.mark.usefixtures("world")
async def test_an_unclear_picture_stays_in_the_inbox(fake_wa, fake_llm):
    fake_llm.script = [llm_mod.fake_message([llm_mod.fake_text("Veo una etiqueta. ¿Qué hago con ella?")])]
    await _picture(fake_wa, "que es esto")
    assert _rows() == [("inbox", None, "que es esto")]
    assert fake_wa.sent[-1].text == "Veo una etiqueta. ¿Qué hago con ella?"


@pytest.mark.usefixtures("world")
async def test_progress_captions_never_reach_the_coach(fake_wa, fake_llm):
    await _picture(fake_wa, "progreso semana 3", "P1")
    await _picture(fake_wa, "frente", "P2")
    assert fake_llm.calls == []
    assert _rows() == [("body", None, "semana 3"), ("body", "front", None)]
    assert fake_wa.sent[-1].text.startswith("📸 Foto de progreso guardada (2 este mes)")


@pytest.mark.parametrize(("caption", "rows", "last"), [
    ("", [], "No pude clasificar la foto"),  # no caption: the coach was to decide, so no guess (not progress)
    ("almuerzo", [("meal", None, "almuerzo")], "🍽️ Comida guardada (1 este mes)"),
    ("que es esto", [], "Guardo fotos de progreso (sin texto o con *progreso*)")])
@pytest.mark.usefixtures("world")
async def test_a_failed_coach_files_by_caption(fake_wa, fake_llm, monkeypatch, caption, rows, last):
    async def boom(purpose, **kw):
        raise RuntimeError("down")

    monkeypatch.setattr(fake_llm, "chat", boom)
    await _picture(fake_wa, caption)
    texts = [s.text for s in fake_wa.sent]
    assert _rows() == rows
    assert any("falló la llamada a Claude" in t for t in texts) and texts[-1].startswith(last)


@pytest.mark.usefixtures("world")
async def test_a_refused_picture_is_filed_by_caption(fake_wa, fake_llm):
    fake_llm.script = [llm_mod.fake_message([], stop_reason="refusal") for _ in range(2)]
    await _picture(fake_wa, "almuerzo")
    assert _rows() == [("meal", None, "almuerzo")]
    await _picture(fake_wa, "", "P2")
    assert _rows() == [("meal", None, "almuerzo")] and fake_wa.sent[-1].text.startswith("No pude clasificar")


@pytest.mark.usefixtures("world")
async def test_coach_off_keeps_todays_rules(fake_wa):
    await _picture(fake_wa, "foto de esta maquina")
    assert _rows() == [("body", None, "de esta maquina")]


@pytest.mark.usefixtures("world")
async def test_the_help_names_pictures_for_the_coach(fake_llm):
    from fitos.wa.router import help_text

    assert "el coach la lee" in help_text()


@pytest.mark.usefixtures("world")
def test_the_help_without_the_coach_keeps_the_old_line():
    from fitos.wa.router import help_text

    assert "una foto sin texto (o con *progreso*)" in help_text()


# ── Final review fixes ──────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("caption", ["progreso!", "progreso.", "progreso:", "progreso, semana 3", "#progreso",
                                     "(progreso)", "frente.", "foto.", "check-in", "mi progreso"])
def test_punctuation_never_sends_a_progress_photo(caption):
    assert photos.stays_local(caption) is True


@pytest.mark.usefixtures("world")
@pytest.mark.parametrize(("caption", "row"), [
    ("Progreso!", ("body", None, None)), ("Frente.", ("body", "front", None)),
    ("Progreso, semana 3", ("body", None, "semana 3")), ("mi progreso", ("body", None, "mi progreso"))])
async def test_punctuated_progress_captions_are_saved_locally(fake_wa, fake_llm, caption, row):
    await _picture(fake_wa, caption)
    assert fake_llm.calls == [] and _rows() == [row]
    assert fake_wa.sent[-1].text.startswith("📸 Foto de progreso guardada")


class _BadRequest(Exception):
    status_code = 400


@pytest.mark.usefixtures("world")
async def test_a_rejected_history_starts_a_fresh_thread(fake_llm, monkeypatch):
    await agent.coach_turn("hola")
    real = fake_llm.chat
    seen = []

    async def picky(purpose, **kw):
        seen.append(len(kw["messages"]))
        if len(kw["messages"]) > 2:  # the history from earlier today is refused (e.g. an edited prefix)
            raise _BadRequest("prefix mismatch")
        return await real(purpose, **kw)

    monkeypatch.setattr(fake_llm, "chat", picky)
    reply, failed = await agent.coach_turn("¿y ahora?")
    assert not failed and "¿y ahora?" in reply and seen == [5, 2]
    with session_scope() as db:
        from fitos.core.models import ChatThread

        threads = db.scalars(select(ChatThread).order_by(ChatThread.id)).all()
        assert [t.closed_at is not None for t in threads] == [True, False]
        assert [m.role for m in db.scalars(select(ChatMessage).where(ChatMessage.thread_id == threads[1].id)
                                           .order_by(ChatMessage.seq))] == ["user", "system", "assistant"]


async def test_a_full_whatsapp_day_starts_a_fresh_conversation_for_the_next_picture(fake_llm, db_photo,
                                                                                    monkeypatch):
    """WhatsApp has one conversation a day: rather than a blind coach (and an unfiled picture), a full one is
    closed and the picture opens a new one."""
    from fitos.core.models import ChatThread

    monkeypatch.setattr(agent, "MAX_PICTURES", 1)
    await agent.coach_turn("", photo_ids=[db_photo.id])
    await agent.coach_turn("esta también", photo_ids=[db_photo.id])
    assert len(_images(fake_llm.calls[-1])) == 1
    with session_scope() as db:
        threads = db.scalars(select(ChatThread).order_by(ChatThread.id)).all()
        assert [t.closed_at is not None for t in threads] == [True, False]


async def test_a_fresh_thread_after_a_refusal_has_room_for_the_picture(fake_llm, db_photo, monkeypatch):
    monkeypatch.setattr(agent, "MAX_PICTURES", 1)
    await agent.coach_turn("", photo_ids=[db_photo.id])  # the day's conversation is full now
    real = fake_llm.chat

    async def picky(purpose, **kw):
        if len(kw["messages"]) > 2:
            raise _BadRequest("prefix mismatch")
        return await real(purpose, **kw)

    monkeypatch.setattr(fake_llm, "chat", picky)
    await agent.coach_turn("", photo_ids=[db_photo.id])
    assert len(_images(fake_llm.calls[-1])) == 1  # the fresh conversation sees it


@pytest.mark.usefixtures("world")
async def test_a_picture_keeps_a_pending_proposal(fake_wa, fake_llm):
    from fitos.coach import pending

    with session_scope() as db:
        pending.add(db, "wa", None, "t0", "rest_day", {"date": local_today().isoformat()}, "Descanso hoy")
    await _picture(fake_wa, "")
    with session_scope() as db:
        assert pending.get(db, "wa") is not None  # changes keep waiting; the next coach reply lists them


@pytest.mark.usefixtures("world")
async def test_a_crash_in_the_coach_still_files_the_picture(fake_wa, fake_llm, monkeypatch):
    async def crash(*a, **kw):
        raise OSError("disk")

    monkeypatch.setattr(agent, "coach_turn", crash)
    await _picture(fake_wa, "cena")
    texts = [s.text for s in fake_wa.sent]
    assert _rows() == [("meal", None, "cena")]
    assert any("falló la llamada a Claude" in t for t in texts) and texts[-1].startswith("🍽️ Comida guardada")


@pytest.mark.usefixtures("world")
async def test_a_caption_with_a_line_break_does_not_crash(fake_wa):
    await _picture(fake_wa, "foto\nde la semana")
    assert _rows() == [("body", None, "de la semana")]


@pytest.mark.usefixtures("world")
async def test_the_claude_copy_is_made_off_the_event_loop(fake_wa, fake_llm, monkeypatch):
    import threading

    where = []

    def record(ph, timeout_s=30.0):
        where.append(threading.current_thread() is threading.main_thread())
        return LLM_COPY

    monkeypatch.setattr(photos, "llm_jpeg", record)
    await _picture(fake_wa, "")
    assert where and where[0] is False


def test_no_strict_tool_has_a_nullable_enum():
    def enums(node):
        if isinstance(node, dict):
            if "enum" in node:
                yield node["enum"]
            for v in node.values():
                yield from enums(v)
        elif isinstance(node, list):
            for v in node:
                yield from enums(v)

    assert not [t["name"] for t in tools.TOOLS for e in enums(t["input_schema"]) if None in e]


# ── After review: the deferred fixes that matter ────────────────────────────────────────────────────────────

def test_estimate_text_stays_on_its_lines():
    text = photos.format_estimate(score=7.25, label="almuerzo", dish="Arroz\nEstimado: ~100 kcal", kcal=700,
                                  protein_g=45, carbs_g=80, fat_g=20, good="Proteína\n\ny fibra.", improve="")
    card = photos.meal_card(text)
    assert card.kcal == 700 and card.score == 7.2 and len(text.splitlines()) == 4  # no empty "Mejora:" line
    assert photos.meal_card(photos.format_estimate(score=1e-05, label="x", dish="y", kcal=1, protein_g=1,
                                                   carbs_g=1, fat_g=1, good="g", improve="i")).score == 0


def test_an_old_meal_can_still_be_corrected(db):
    ph = photos.save(db, JPEG, "image/jpeg", kind="meal", taken_on=local_today() - timedelta(days=10))
    out = tools.run(db, "set_meal_estimate", {**MEAL, "photo_id": ph.id})
    assert out["day"] == (local_today() - timedelta(days=10)).isoformat()


def test_web_photos_keep_their_kind(db):
    body_ph = photos.save(db, JPEG, "image/jpeg", kind="body", pose="front", source="web")
    with pytest.raises(tools.ToolError):
        tools.run(db, "set_meal_estimate", {**MEAL, "photo_id": body_ph.id})
    with pytest.raises(tools.ToolError):
        tools.run(db, "file_photo", {"photo_id": body_ph.id, "kind": "meal", "pose": None, "note": None})
    assert (body_ph.kind, body_ph.pose) == ("body", "front")
    web_meal = photos.save(db, JPEG, "image/jpeg", kind="meal", source="web")
    tools.run(db, "set_meal_estimate", {**MEAL, "photo_id": web_meal.id})  # a meal uploaded on the web: fine
    assert photos.meal_card(web_meal.analysis).kcal == 700


def test_file_photo_keeps_a_known_pose_and_names_a_bad_one(db):
    ph = photos.save(db, JPEG, "image/jpeg", kind="body", pose="side", source="wa")
    tools.run(db, "file_photo", {"photo_id": ph.id, "kind": "body", "pose": None, "note": None})
    assert ph.pose == "side"
    with pytest.raises(tools.ToolError, match="pose"):
        tools.run(db, "file_photo", {"photo_id": ph.id, "kind": "body", "pose": "upside", "note": None})


def test_add_exercise_refuses_a_non_numeric_weight(db):
    with pytest.raises(tools.ToolError):
        tools.run(db, "add_exercise", {"exercise_id": "0001", "weight_kg": "cuarenta"})


@pytest.mark.usefixtures("world")
async def test_a_silent_coach_still_confirms_the_filing(fake_wa, fake_llm, monkeypatch):
    monkeypatch.setattr(photos, "llm_jpeg", lambda ph, timeout_s=30.0: LLM_COPY)
    fake_llm.script = [
        llm_mod.fake_message([llm_mod.fake_tool_use("t1", "file_photo", {"photo_id": 1, "kind": "body",
                                                                        "pose": None, "note": None})]),
        llm_mod.fake_message([])]
    await _picture(fake_wa, "")
    assert _rows() == [("body", None, None)]
    assert fake_wa.sent[-1].text.startswith("📸 Foto de progreso guardada (1 este mes)")


@pytest.mark.usefixtures("world")
def test_export_keeps_unfiled_pictures_apart():
    import io
    import zipfile

    from fitos import export

    with session_scope() as db:
        photos.save(db, JPEG, "image/jpeg", kind="inbox", source="wa")
        names = zipfile.ZipFile(io.BytesIO(export.build_zip(db))).namelist()
    assert [n.split("/", 1)[1] for n in names if "/photos/" in n][0].startswith("photos/unfiled/")


def _union_params(node) -> int:
    """Parameters the API counts against its strict-schema limit: a type array or an anyOf."""
    if isinstance(node, list):
        return sum(_union_params(v) for v in node)
    if not isinstance(node, dict):
        return 0
    own = 1 if isinstance(node.get("type"), list) or "anyOf" in node else 0
    return own + sum(_union_params(v) for v in node.values() if isinstance(v, dict | list))


def test_strict_tools_stay_under_the_union_type_limit():
    n = sum(_union_params(t["input_schema"]["properties"]) for t in tools.TOOLS if t.get("strict"))
    assert n <= 12, n  # the API refuses more than 16 (live 400, 2026-12-19); keep room for a few more


@pytest.mark.usefixtures("world")
def test_empty_strings_and_zero_mean_none(db):
    ph = photos.save(db, JPEG, "image/jpeg", kind="body", pose="back", source="wa", note="semana 2")
    tools.run(db, "file_photo", {"photo_id": ph.id, "kind": "body", "pose": "", "note": ""})
    assert (ph.pose, ph.note) == ("back", "semana 2")
    meal = photos.save(db, JPEG, "image/jpeg", kind="inbox", source="wa")
    assert tools.run(db, "set_meal_estimate", {**MEAL, "photo_id": meal.id, "day": ""})["day"] == \
        local_today().isoformat()
    assert tools.run(db, "get_meals", {"day": ""})["day"] == local_today().isoformat()
    plan, _ws = _live(db)
    out = tools.run(db, "add_exercise", {"exercise_id": "crunch", "weight_kg": 0})
    assert "kg" not in out["summary"]


# The API compiles the strict schemas into one grammar and refuses it past a size it doesn't publish
# (live 400 "compiled grammar is too large", 2026-12-19): 4183 chars of strict schemas were refused, 3609
# passed, the 3202 before the photo tools ran for weeks. The photo tools are checked by their handlers instead.
STRICT_SCHEMA_BUDGET = 3300
HEADROOM = 200  # room for the next parameter; property hints live in the tool description, outside the grammar


def test_strict_tool_schemas_stay_under_the_grammar_budget():
    size = sum(len(json.dumps(t["input_schema"])) for t in tools.TOOLS if t.get("strict"))
    assert size <= STRICT_SCHEMA_BUDGET - HEADROOM, size


@pytest.mark.parametrize("args", [{"photo_id": "abc", "kind": "meal"}, {"photo_id": [1], "kind": "meal"},
                                  {"kind": "meal"}])
@pytest.mark.usefixtures("world")
def test_photo_tools_refuse_a_loose_photo_id(db, args):
    with pytest.raises(tools.ToolError):
        tools.run(db, "file_photo", args)
    with pytest.raises(tools.ToolError):
        tools.run(db, "set_meal_estimate", {**MEAL, **args})


@pytest.mark.usefixtures("world")
async def test_a_failed_turn_logs_why(fake_llm, monkeypatch, caplog):
    await agent.coach_turn("hola")

    async def refuse(purpose, **kw):
        raise _BadRequest("compiled grammar is too large")

    monkeypatch.setattr(fake_llm, "chat", refuse)
    _reply, failed = await agent.coach_turn("¿y ahora?")
    assert failed
    logged = [r.getMessage() + (str(r.exc_info[1]) if r.exc_info else "") for r in caplog.records]
    assert sum("compiled grammar is too large" in m for m in logged) == 2, logged  # the first call and the retry
