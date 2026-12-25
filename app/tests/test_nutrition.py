"""Nutrition: targets from the person's own data (wearable expenditure, scale BMR or a formula) and the day's intake
summed from meal-photo estimates. All values are synthetic."""

from __future__ import annotations

import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from fitos.body import nutrition, photos
from fitos.body import service as body
from fitos.core import prefs
from fitos.core.models import BodyMetric
from fitos.core.settings import get_settings
from fitos.core.timeutil import fmt_date, local_today
from fitos.integrations import common, whoop
from fitos.main import app

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 2000


@pytest.fixture
def vault(monkeypatch, tmp_path):
    s = get_settings()
    monkeypatch.setattr(s, "data_dir", tmp_path)
    monkeypatch.setattr(s, "secrets_key", "k" * 40)


def _wearable(db, on: date, kcal_by_day: dict[date, float]) -> None:
    """An active WHOOP with `day_kcal` on the given days."""
    common.vault_write(whoop.VAULT, {"access_token": "a", "refresh_token": "r", "expires_at": 0})
    prefs.set_(db, whoop.STATUS_PREF, {"latest": on.isoformat(), "last_error": None})
    db.add_all([BodyMetric(kind="day_kcal", value=v, measured_on=d, source="whoop") for d, v in kcal_by_day.items()])
    db.flush()


def _person(db, on: date, weight: float = 80.0, **kw) -> None:
    prof = body.ensure_defaults(db)
    prof.primary_goal = kw.get("goal", "recomp")
    prof.sex = kw.get("sex", "male")
    prof.height_cm = kw.get("height_cm")
    prof.birth_date = kw.get("birth_date")
    prof.days_per_week = kw.get("days_per_week", 4)
    db.add(BodyMetric(kind="weight_kg", value=weight, measured_on=on - timedelta(days=1), source="manual"))
    db.flush()


def _meal(db, on: date, analysis: str | None, kind: str = "meal") -> None:
    ph = photos.save(db, JPEG, "image/jpeg", taken_on=on, kind=kind)
    if analysis is not None:
        photos.update(db, ph, analysis=analysis)


def _est(kcal: int, p: int, c: int, f: int) -> str:
    return f"Nota: 7/10 · comida\nEstimado: ~{kcal} kcal · proteína ~{p} g · carbohidrato ~{c} g · grasa ~{f} g."


def test_targets_by_goal():
    assert nutrition.compute_targets(80, "recomp", 2400) == {
        "kcal": 2400, "protein_g": 160, "carbs_g": 280, "fat_g": 70, "protein_per_meal_g": 40}
    # cutting: less fat per kilo (0.7 g) so the deficit doesn't come all out of the carbs
    assert nutrition.compute_targets(80, "fat_loss", 2400) == {
        "kcal": 1900, "protein_g": 175, "carbs_g": 180, "fat_g": 55, "protein_per_meal_g": 45}
    # fat never below 20% of kcal
    assert nutrition.compute_targets(50, "hypertrophy", 3000)["fat_g"] == 75
    # an unknown goal is treated as recomposition
    assert nutrition.compute_targets(80, "???", 2400) == nutrition.compute_targets(80, "recomp", 2400)


def test_bmr_and_activity():
    assert nutrition.mifflin_bmr(80, 180, 30, "male") == 1780
    assert nutrition.mifflin_bmr(60, 165, 30, "female") == pytest.approx(1320.25)
    assert [nutrition.activity_factor(d) for d in (2, 4, 6)] == [1.375, 1.55, 1.725]


def test_tdee_prefers_the_wearable_and_skips_today(db, vault):
    on = local_today()
    _person(db, on)
    days = {on - timedelta(days=i): 1900 + 100 * i for i in range(1, 7)}  # 2000 … 2500
    _wearable(db, on, days | {on: 600})  # today is partial
    assert nutrition.estimate_tdee(db, on) == (2250.0, "wearable", 6)
    t = nutrition.targets(db, on)
    assert (t.kcal, t.tdee, t.tdee_source, t.tdee_days, t.weight_kg, t.goal) == (2250, 2250, "wearable", 6, 80.0,
                                                                                  "recomp")


def test_tdee_falls_back_to_scale_bmr_then_formula(db, vault):
    on = local_today()
    _person(db, on, height_cm=180, birth_date=date(on.year - 30, 1, 1))  # 30 years old
    _wearable(db, on, {on - timedelta(days=i): 2400 for i in range(1, 5)})  # only 4 days: not enough
    db.add(BodyMetric(kind="bmr_kcal", value=1800, measured_on=on - timedelta(days=3), source="renpho"))
    db.flush()
    assert nutrition.estimate_tdee(db, on) == (pytest.approx(2790.0), "scale_bmr", 0)

    db.query(BodyMetric).filter(BodyMetric.kind == "bmr_kcal").delete()
    db.flush()
    kcal, src, n = nutrition.estimate_tdee(db, on)
    assert (src, n) == ("formula", 0) and kcal == pytest.approx(1780 * 1.55)

    body.get_profile(db).height_cm = None
    db.flush()
    assert nutrition.estimate_tdee(db, on) is None and nutrition.targets(db, on) is None


def test_no_weight_no_targets(db):
    on = local_today()
    prof = body.ensure_defaults(db)
    prof.height_cm, prof.birth_date = 180, date(1990, 1, 1)
    db.flush()
    assert nutrition.targets(db, on) is None


def test_days_sum_meals_and_mark_complete(db):
    on = local_today()
    _meal(db, on, _est(500, 30, 50, 20))
    _meal(db, on, _est(700, 40, 60, 25))
    _meal(db, on, "rico")  # free text: a meal without numbers
    _meal(db, on - timedelta(days=1), _est(400, 20, 30, 10))
    _meal(db, on, _est(900, 90, 90, 90), kind="body")  # body photos never count
    today, yesterday = nutrition.days(db, on - timedelta(days=1), on)
    assert today == nutrition.DayIntake(on, meals=3, kcal=1200, protein_g=70, carbs_g=110, fat_g=45, complete=False)
    assert (yesterday.day, yesterday.meals, yesterday.kcal) == (on - timedelta(days=1), 1, 400)

    _meal(db, on, None)  # no analysis yet: a meal, no numbers
    _meal(db, on, _est(300, 20, 30, 10))
    today = nutrition.days(db, on, on)[0]
    assert (today.meals, today.kcal, today.complete) == (5, 1500, True)


def test_week_averages_only_complete_days(db):
    on = local_today()
    for kcal, p in ((800, 40), (800, 40), (800, 40)):
        _meal(db, on - timedelta(days=1), _est(kcal, p, 80, 30))
    _meal(db, on, _est(600, 20, 70, 20))
    w = nutrition.week(db, on)
    assert len(w["days"]) == 7 and w["days"][0].day == on and w["days"][-1].day == on - timedelta(days=6)
    assert w["complete"] == 1
    assert (w["avg"].kcal, w["avg"].protein_g, w["avg"].meals) == (2400, 120, 3)
    assert w["protein_per_meal"] == pytest.approx(35.0)  # (40·3 + 20) / 4 meals


def test_week_without_complete_days(db):
    on = local_today()
    _meal(db, on, _est(600, 20, 70, 20))
    w = nutrition.week(db, on)
    assert w["complete"] == 0 and w["avg"] is None and w["protein_per_meal"] == pytest.approx(20.0)
    assert nutrition.week(db, on - timedelta(days=30))["protein_per_meal"] is None


def test_nutrition_page_shows_targets_today_and_meals(db, vault):
    on = local_today()
    _person(db, on)
    body.get_profile(db).onboarded = True
    _wearable(db, on, {on - timedelta(days=i): 2400 for i in range(1, 7)})
    _meal(db, on, _est(650, 32, 45, 38))
    db.commit()
    with TestClient(app) as c:
        html = c.get("/nutricion").text
    assert 'id="metas"' in html and "2400 kcal" in html and "160 g" in html
    assert "6 días" in html  # where the expenditure comes from
    assert 'id="hoy"' in html and "1 comida" in html and "Incompleto" in html
    assert 'id="semana"' in html and 'id="comidas"' in html and 'class="meal-card' in html
    assert "45 g" in html and "38 g" in html  # the card shows carbs and fat
    assert "grasa 0.9 g por kilo" in html


def _plate(dish: str, score: int = 6) -> str:
    return f"Nota: {score}/10 · desayuno\nPlato: {dish}\nEstimado: ~500 kcal · proteína ~30 g."


def test_dishes_group_the_photos_of_the_same_plate(db):
    on = local_today()
    _meal(db, on - timedelta(days=3), _plate("4 huevos, 1 arepa, café negro."))
    _meal(db, on - timedelta(days=2), _plate("Pollo con arroz.", 8))
    _meal(db, on - timedelta(days=1), _plate("4 Huevos, 1 arepa, cafe negro"))  # same plate, typed another way
    _meal(db, on - timedelta(days=1), _plate("3 huevos, 1 arepa, café negro."))  # another amount: another plate
    _meal(db, on - timedelta(days=5), None)  # not analysed yet: nothing says they are the same food
    _meal(db, on - timedelta(days=6), "rico")
    _meal(db, on - timedelta(days=6), None, kind="body")
    dishes = nutrition.dishes(db)
    assert [(d.name, d.days) for d in dishes[:3]] == [
        ("4 Huevos, 1 arepa, cafe negro", [on - timedelta(days=1), on - timedelta(days=3)]),
        ("3 huevos, 1 arepa, café negro", [on - timedelta(days=1)]),
        ("Pollo con arroz", [on - timedelta(days=2)])]
    assert [(d.name, len(d.meals)) for d in dishes[3:]] == [(None, 1), (None, 1)]


def test_a_dish_eaten_twice_in_a_day_counts_that_day_once(db):
    on = local_today()
    for _i in range(2):
        _meal(db, on, _plate("Yogur griego."))
    [dish] = nutrition.dishes(db)
    assert dish.days == [on] and len(dish.meals) == 2


def test_meals_are_a_gallery_with_the_days_of_each_dish(db):
    on = local_today()
    body.ensure_defaults(db).onboarded = True
    for back in (1, 3, 8):
        _meal(db, on - timedelta(days=back), _plate("4 huevos, 1 arepa."))
    _meal(db, on - timedelta(days=2), _plate("Pollo con arroz.", 8))
    db.commit()
    with TestClient(app) as c:
        html = c.get("/nutricion").text
    meals = html[html.index('id="comidas"'):]
    assert meals.count('class="meal-card') == 2 and "3 días" in meals  # one tile per dish
    eggs = meals[meals.index('<dialog id="dish-'):meals.index("</dialog>")]
    for back in (1, 3, 8):
        assert fmt_date(on - timedelta(days=back)) in eggs
    assert fmt_date(on - timedelta(days=2)) not in eggs


@pytest.mark.parametrize(("label", "slot"), [
    ("desayuno", "breakfast"), ("Breakfast", "breakfast"), ("almuerzo", "lunch"), ("lunch", "lunch"),
    ("comida", "dinner"), ("Cena", "dinner"), ("dinner", "dinner"), ("post-entreno", "post_workout"),
    ("snack post-entreno", "post_workout"), ("comida post entreno", "post_workout"),
    ("post-workout snack", "post_workout"), ("onces", None), ("", None), (None, None)])
def test_meal_slot_from_the_name_the_coach_gave_it(label, slot):
    assert nutrition.meal_slot(label) == slot


def test_the_gallery_filters_by_the_meals_you_have(db):
    on = local_today()
    body.ensure_defaults(db).onboarded = True
    _meal(db, on, _plate("4 huevos."))
    _meal(db, on - timedelta(days=1), _plate("4 huevos.").replace("desayuno", "comida"))  # the same plate, at night
    _meal(db, on, _plate("Batido.").replace("desayuno", "snack post-entreno"))
    _meal(db, on, _plate("Fruta.").replace("desayuno", "onces"))
    assert [d.slots for d in nutrition.dishes(db)] == [{"breakfast", "dinner"}, {"post_workout"}, set()]
    db.commit()
    with TestClient(app) as c:
        html = c.get("/nutricion").text
        assert re.findall(r'data-slot="(\w*)"', html) == ["", "breakfast", "dinner", "post_workout"]  # no lunch: no chip
        assert 'data-slots="breakfast dinner"' in html and 'data-slots=""' in html
        prefs.set_(db, "language", "en")
        db.commit()
        assert "Dinner" in c.get("/nutricion").text


def test_no_filter_when_there_is_nothing_to_tell_apart(db):
    body.ensure_defaults(db).onboarded = True
    _meal(db, local_today(), _plate("4 huevos."))
    db.commit()
    with TestClient(app) as c:
        assert "data-slot=" not in c.get("/nutricion").text


def test_nutrition_page_says_the_goal_fat_per_kilo(db, vault):
    on = local_today()
    _person(db, on)
    prof = body.get_profile(db)
    prof.onboarded, prof.primary_goal = True, "fat_loss"
    _wearable(db, on, {on - timedelta(days=i): 2400 for i in range(1, 7)})
    db.commit()
    with TestClient(app) as c:
        html = c.get("/nutricion").text
    assert "grasa 0.7 g por kilo" in html and "grasa 0.9 g" not in html


def test_nutrition_page_without_data_explains_how(db):
    on = local_today()
    body.ensure_defaults(db).onboarded = True
    _meal(db, on, _est(650, 32, 45, 38))
    db.commit()
    with TestClient(app) as c:
        r = c.get("/nutricion")
    assert r.status_code == 200 and "Registra tu peso" in r.text and 'id="metas"' not in r.text
    assert 'class="meal-card' in r.text


def test_nutrition_tab_in_nav_and_more(db):
    body.ensure_defaults(db).onboarded = True
    db.commit()
    with TestClient(app) as c:
        assert 'href="/nutricion"' in c.get("/").text
        assert 'href="/nutricion"' in c.get("/mas").text


def test_expenditure_is_rounded_like_the_kcal_target(db, vault):
    on = local_today()
    _person(db, on)
    _wearable(db, on, {on - timedelta(days=i): 2410 for i in range(1, 7)})
    t = nutrition.targets(db, on)
    assert (t.tdee, t.kcal) == (2400, 2400)  # "expenditure 2410" next to a 2400 target reads like a mistake


def test_meal_upload_button_says_upload_in_english(db):
    body.ensure_defaults(db).onboarded = True
    prefs.set_(db, "language", "en")
    db.commit()
    with TestClient(app) as c:
        for page in ("/nutricion", "/progreso"):
            html = c.get(page).text
            assert "Upload photos" in html and "Move up" not in html, page
