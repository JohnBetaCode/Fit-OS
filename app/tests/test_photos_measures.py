"""Progress photos (WhatsApp and web) and tape measurements."""

from __future__ import annotations

import io
import zipfile

import pytest
from factories import make_profile
from fastapi.testclient import TestClient
from sqlalchemy import select

from fitos.body import photos
from fitos.body import service as body
from fitos.core.db import session_scope
from fitos.core.models import BodyMetric, ProgressPhoto, WaMessage
from fitos.main import app
from fitos.wa import outbox
from fitos.wa.router import handle_incoming, parse_measurements

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 2000


@pytest.fixture
def world():
    with session_scope() as db:
        make_profile(db, sex="male", onboarded=True)


def test_parse_measurements():
    assert parse_measurements("cintura 84, pecho 102,5") == [("waist_cm", 84.0), ("chest_cm", 102.5)]
    assert parse_measurements("waist 33 and body fat 18 %") == [("waist_cm", 33.0), ("body_fat_pct", 18.0)]
    for text in ("10x40", "8x60 rir2", "peso 80", "hoy", "cintura", "cintura 84 me siento bien"):
        assert parse_measurements(text) == [], text


async def _incoming(**kw) -> int:
    with session_scope() as db:
        m = WaMessage(direction="in", chat_id="g", status="received", **kw)
        db.add(m)
        db.flush()
        return m.id


async def test_measurements_over_whatsapp(world, fake_wa):
    await handle_incoming(await _incoming(body="cintura 84 y brazo 36", kind="text"))
    await outbox.drain_once()
    assert fake_wa.sent[-1].text.startswith("📏 Anotado: cintura 84 cm, brazo 36 cm")
    await handle_incoming(await _incoming(body="cintura 400", kind="text"))
    await outbox.drain_once()
    assert "no parece real" in fake_wa.sent[-1].text
    with session_scope() as db:
        assert {m.kind: m.value for m in db.scalars(select(BodyMetric))} == {"waist_cm": 84, "arm_cm": 36}


async def test_photo_over_whatsapp(world, fake_wa):
    fake_wa.files["http://localhost:3000/api/files/default/ABC.jpeg"] = (JPEG, "image/jpeg")
    media = {"url": "http://localhost:3000/api/files/default/ABC.jpeg", "mimetype": "image/jpeg"}
    await handle_incoming(await _incoming(body="", kind="media", media=media, wa_id="ABC"))
    await handle_incoming(await _incoming(body="progreso frente", kind="media", media=media, wa_id="ABD"))
    await handle_incoming(await _incoming(body="mi almuerzo", kind="media", media=media, wa_id="ABE"))
    await handle_incoming(await _incoming(body="espalda", kind="media", media=media, wa_id="ABF"))
    await handle_incoming(await _incoming(body="mira esto", kind="media", media=media, wa_id="ABG"))
    await outbox.drain_once()
    texts = [s.text for s in fake_wa.sent]
    assert texts[0].startswith("📸 Foto de progreso guardada (1 este mes)") and "(2 este mes)" in texts[1]
    assert texts[2].startswith("🍽️ Comida guardada (1 este mes)")       # its own count
    assert "(3 este mes)" in texts[3]
    assert "y de comidas (con *comida*)" in texts[4]
    with session_scope() as db:
        rows = db.scalars(select(ProgressPhoto).order_by(ProgressPhoto.id)).all()
        assert [(r.source, r.kind, r.pose, r.note) for r in rows] == [
            ("wa", "body", None, None), ("wa", "body", "front", "frente"), ("wa", "meal", None, "mi almuerzo"),
            ("wa", "body", "back", None)]
        f = photos.file_of(rows[0])
        assert f.read_bytes() == JPEG and (f.stat().st_mode & 0o777) == 0o600


async def test_meal_saved_over_whatsapp_links_to_nutrition(world, fake_wa, monkeypatch):
    from fitos.core.settings import get_settings

    monkeypatch.setattr(get_settings(), "portal_base_url", "https://fit.example")
    fake_wa.files["http://localhost:3000/api/files/default/M1.jpeg"] = (JPEG, "image/jpeg")
    media = {"url": "http://localhost:3000/api/files/default/M1.jpeg", "mimetype": "image/jpeg"}
    await handle_incoming(await _incoming(body="almuerzo", kind="media", media=media, wa_id="M1"))
    await handle_incoming(await _incoming(body="", kind="media", media=media, wa_id="M2"))
    await outbox.drain_once()
    meal, body_photo = [s.text for s in fake_wa.sent]
    assert meal.endswith("https://fit.example/nutricion#comidas")
    assert body_photo.endswith("https://fit.example/progreso#fotos")


async def test_photo_without_download(world, fake_wa):
    await handle_incoming(await _incoming(body="", kind="media", media={"url": None}, wa_id="X1"))
    await outbox.drain_once()
    assert "No pude bajar la foto" in fake_wa.sent[-1].text


def test_web_measures_photos_and_export(world):
    with TestClient(app) as c:
        assert c.post("/progreso/medidas", data={"waist_cm": "85,5", "chest_cm": ""}).status_code == 200
        assert c.post("/progreso/medidas", data={"waist_cm": "500"}).status_code == 400
        r = c.post("/progreso/fotos", files=[("files", ("a.jpg", JPEG, "image/jpeg")),
                                             ("files", ("b.jpg", JPEG, "image/jpeg"))])
        assert r.status_code == 200
        assert c.post("/progreso/fotos", files=[("files", ("a.txt", b"hi", "text/plain"))]).status_code == 400
        html = c.get("/progreso").text
        assert "Fotos de progreso" in html and "Primera" not in html and "85.5" in html
        with session_scope() as db:
            ids = [p.id for p in db.scalars(select(ProgressPhoto))]
        img = c.get(f"/fotos/{ids[0]}")
        assert img.status_code == 200 and img.content == JPEG and "private" in img.headers["cache-control"]
        z = zipfile.ZipFile(io.BytesIO(c.get("/ajustes/exportar").content))
        assert sum("/photos/" in n for n in z.namelist()) == 2
        assert c.post(f"/progreso/fotos/{ids[0]}/borrar").status_code == 200
        assert c.get(f"/fotos/{ids[0]}").status_code == 404
    with session_scope() as db:
        assert body.latest_metric(db, "waist_cm").value == 85.5


def test_caption_kind():
    assert photos.caption_kind("") == ("body", None)
    assert photos.caption_kind("almuerzo con mi mama") == ("meal", None)
    assert photos.caption_kind("lunch") == ("meal", None)
    assert photos.caption_kind("progreso perfil") == ("body", "side")


def test_library_kinds_and_analysis(world):
    with TestClient(app) as c:
        c.post("/progreso/fotos", files=[("files", ("a.jpg", JPEG, "image/jpeg"))])
        c.post("/progreso/fotos", data={"kind": "meal"}, files=[("files", ("b.jpg", JPEG, "image/jpeg"))])
        assert c.post("/progreso/fotos", data={"kind": "drink"},
                      files=[("files", ("c.jpg", JPEG, "image/jpeg"))]).status_code == 400
        with session_scope() as db:
            body_id, meal_id = [p.id for p in db.scalars(select(ProgressPhoto).order_by(ProgressPhoto.id))]
            photos.update(db, db.get(ProgressPhoto, meal_id), analysis="~70 g proteína, ~900 kcal")
        html = c.get("/nutricion").text
        assert 'id="comidas"' in html and "~70 g proteína, ~900 kcal" in html
        assert c.post(f"/progreso/fotos/{body_id}/tipo", data={"kind": "meal"}).status_code == 200
        assert c.post(f"/progreso/fotos/{body_id}/tipo", data={"kind": "drink"}).status_code == 400
        z = zipfile.ZipFile(io.BytesIO(c.get("/ajustes/exportar").content))
        assert sum("/photos/meals/" in n for n in z.namelist()) == 2
    with session_scope() as db:
        meal = db.get(ProgressPhoto, meal_id)
        assert meal.analyzed_at is not None
        photos.update(db, meal, analysis="")
        assert meal.analysis is None and meal.analyzed_at is None
        with pytest.raises(ValueError):
            photos.update(db, meal, pose="front")              # meals have no pose


def test_photos_cli(world, capsys, tmp_path):
    import json

    from fitos.cli_domain import _photos_list, _photos_set

    with session_scope() as db:
        a = photos.save(db, JPEG, "image/jpeg").id
        b = photos.save(db, JPEG, "image/jpeg", kind="meal").id

    class Args:
        kind = None
        since = ""
        pending = True

    _photos_list(Args())
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r["id"] for r in rows] == [a, b] and rows[0]["file"].endswith(".jpg")
    note = tmp_path / "a.txt"
    note.write_text("Grasa ~17 %", encoding="utf-8")

    class Set:
        id = a
        kind = None
        pose = "front"
        analysis = None
        analysis_file = str(note)

    assert _photos_set(Set()) == 0
    assert "analysis saved" in capsys.readouterr().out  # its own confirmation line, not JSON
    _photos_list(Args())
    assert [json.loads(line)["id"] for line in capsys.readouterr().out.splitlines()][-1] == b
    with session_scope() as db:
        ph = db.get(ProgressPhoto, a)
        assert (ph.pose, ph.analysis) == ("front", "Grasa ~17 %")


ANALYSIS = """Nota: 6/10 · desayuno
Plato: huevos revueltos, pan integral, aguacate.
Estimado: ~650 kcal · proteína ~32 g · carbohidrato ~30 g · grasa ~45 g.
Bien: proteína de calidad.
Mejora: menos aguacate."""


def test_meal_card_reads_the_analysis():
    card = photos.meal_card(ANALYSIS)
    assert (card.score, card.label, card.kcal, card.protein_g) == (6.0, "desayuno", 650, 32)
    assert card.lines[0] == ("Plato", "huevos revueltos, pan integral, aguacate.")
    assert ("Mejora", "menos aguacate.") in card.lines
    eng = photos.meal_card("Score: 8.5/10 · lunch\nEstimate: ~800 kcal · protein ~55 g")
    assert (eng.score, eng.label, eng.kcal, eng.protein_g) == (8.5, "lunch", 800, 55)
    free = photos.meal_card("~70 g proteína, ~900 kcal")  # free text: no score, shown as is
    assert free.score is None and free.lines == [("", "~70 g proteína, ~900 kcal")]
    assert photos.meal_card(None) is None


def test_meal_card_reads_carbs_and_fat():
    card = photos.meal_card(ANALYSIS)  # "carbohidrato ~30 g · grasa ~45 g"
    assert (card.kcal, card.protein_g, card.carbs_g, card.fat_g) == (650, 32, 30, 45)
    eng = photos.meal_card("Score: 8/10 · lunch\nEstimate: ~800 kcal · protein ~55 g · carbs ~70 g · fat ~20 g")
    assert (eng.carbs_g, eng.fat_g) == (70, 20)
    plural = photos.meal_card("Estimado: ~500 kcal · carbohidratos ~60 g · grasas ~10 g")
    assert (plural.carbs_g, plural.fat_g) == (60, 10)
    assert photos.meal_card("~70 g proteína, ~900 kcal").carbs_g is None


def test_meal_numbers_come_from_the_estimate_line():
    """The plate line mentions grams of foods ("yogur sin grasa 200 g"): those are not the meal's macros."""
    card = photos.meal_card("Nota: 7/10 · cena\nPlato: yogur sin grasa 200 g, pechuga 150 g.\n"
                            "Estimado: ~400 kcal · proteína ~20 g · carbohidrato ~30 g · grasa ~12 g.")
    assert (card.kcal, card.protein_g, card.carbs_g, card.fat_g) == (400, 20, 30, 12)
    no_fat = photos.meal_card("Plato: queso bajo en grasa 30 g.\nEstimado: ~300 kcal · proteína ~25 g")
    assert (no_fat.kcal, no_fat.protein_g, no_fat.fat_g) == (300, 25, None)
    assert photos.meal_card("Plate: nonfat 200 g yogurt").fat_g is None  # free text, a word inside another


def test_meals_show_as_cards_with_score(world):
    with TestClient(app) as c:
        c.post("/progreso/fotos", data={"kind": "meal"}, files=[("files", ("b.jpg", JPEG, "image/jpeg"))])
        c.post("/progreso/fotos", data={"kind": "meal"}, files=[("files", ("c.jpg", JPEG, "image/jpeg"))])
        with session_scope() as db:
            a, b = [p.id for p in db.scalars(select(ProgressPhoto).order_by(ProgressPhoto.id))]
            photos.update(db, db.get(ProgressPhoto, a), analysis=ANALYSIS)
            photos.update(db, db.get(ProgressPhoto, b), analysis=ANALYSIS.replace("6/10", "8/10"))
        html = c.get("/nutricion").text
        meals = html[html.index('id="comidas"'):]
        assert meals.count('class="meal-card') == 1  # the same plate twice: one tile, both photos inside
        assert "6/10" in meals and "8/10" in meals and f'/fotos/{a}"' in meals and f'/fotos/{b}"' in meals
        assert "650 kcal" in meals and "32 g" in meals and "menos aguacate." in meals
        assert "7/10" in meals  # the day's average


def test_a_new_photo_never_shows_the_deleted_one_from_the_browser_cache(world):
    """SQLite gives the id of the last deleted photo to the next one: same address, another picture."""
    def upload(c, data: bytes) -> str:
        c.post("/progreso/fotos", data={"kind": "meal"}, files=[("files", ("a.jpg", data, "image/jpeg"))])
        with session_scope() as db:
            return f"/fotos/{db.scalar(select(ProgressPhoto.id))}"

    with TestClient(app) as c:
        url = upload(c, JPEG)
        first = c.get(url)
        assert "no-cache" in first.headers["cache-control"]  # keep it, but ask before showing it
        tag = {"If-None-Match": first.headers["etag"]}
        again = c.get(url, headers=tag)
        assert again.status_code == 304 and again.content == b""  # unchanged: not sent again
        assert c.post(f"/progreso{url}/borrar", follow_redirects=False).status_code == 303
        assert c.get(url).status_code == 404
        assert upload(c, JPEG + b"1") == url
        new = c.get(url, headers=tag)
        assert new.status_code == 200 and new.content == JPEG + b"1"


def test_meal_photo_actions_return_to_nutrition(world):
    with TestClient(app) as c:
        up = c.post("/progreso/fotos", data={"kind": "meal"}, files=[("files", ("b.jpg", JPEG, "image/jpeg"))],
                    follow_redirects=False)
        assert up.headers["location"] == "/nutricion#comidas"
        body_up = c.post("/progreso/fotos", files=[("files", ("a.jpg", JPEG, "image/jpeg"))], follow_redirects=False)
        assert body_up.headers["location"] == "/progreso#fotos"
        with session_scope() as db:
            meal_id, body_id = [p.id for p in db.scalars(select(ProgressPhoto).order_by(ProgressPhoto.id))]
        # each page's own button brings you back to where you pressed it
        to_body = c.post(f"/progreso/fotos/{meal_id}/tipo", data={"kind": "body"}, follow_redirects=False)
        assert to_body.headers["location"] == "/nutricion#comidas"  # "Es del cuerpo" on Nutrition
        to_meal = c.post(f"/progreso/fotos/{meal_id}/tipo", data={"kind": "meal"}, follow_redirects=False)
        assert to_meal.headers["location"] == "/progreso#fotos"  # "Es una comida" on Progress
        gone = c.post(f"/progreso/fotos/{meal_id}/borrar", follow_redirects=False)  # a meal again
        assert gone.headers["location"] == "/nutricion#comidas"
        html = c.get("/progreso").text
        assert 'id="comidas-link"' in html and 'href="/nutricion#comidas"' in html and 'class="meal-card' not in html


def test_body_photos_are_a_timeline_hidden_until_opened(world):
    from datetime import date

    with TestClient(app) as c:
        for on in ("2026-11-01", "2026-11-15", "2026-11-15"):
            c.post("/progreso/fotos", data={"taken_on": on}, files=[("files", ("a.jpg", JPEG, "image/jpeg"))])
        with session_scope() as db:
            ph = db.scalars(select(ProgressPhoto).where(ProgressPhoto.taken_on == date(2026, 11, 15))).first()
            photos.update(db, ph, pose="front")
        html = c.get("/progreso").text
        section = html[html.index('id="fotos"'):html.index('id="comidas-link"')]
        assert section.count('class="photo-day') == 2 and "2 fotos" in section and "Frente" in section
        # nothing of the body is on screen until a day (or the comparison) is opened
        assert "/fotos/" not in section.split("<details", 1)[0]
        assert "<details open" not in section and "Comparar primera y última" in section
