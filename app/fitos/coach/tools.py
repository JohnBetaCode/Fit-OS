"""Tools del coach (design §8.3, coach v0). Lectura libre; escritura solo validada y auditada.
Esquemas `additionalProperties: false`, todo en `required` (los opcionales aceptan null), sin min/max (los
límites se validan aquí). `strict` solo en las de escritura: the API takes at most 20 strict tools."""

from __future__ import annotations

import json
from collections.abc import Callable
from contextvars import ContextVar
from datetime import date, timedelta
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..body import service as body
from ..core.models import EquipmentProfile, Exercise, PlannedItem, WorkoutSession, WorkoutSet
from ..core.timeutil import local_today
from ..i18n import _
from ..training import service as tr
from ..training import week as wk


class ToolError(Exception):
    pass


# Who a write is attributed to in the audit log: "llm" (WhatsApp / web coach) or "mcp" (an MCP client)
ACTOR: ContextVar[str] = ContextVar("fitos_tool_actor", default="llm")


def _obj(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required if required is not None else list(props),
            "additionalProperties": False}


NUL_INT = {"type": ["integer", "null"]}
NUL_STR = {"type": ["string", "null"]}
NUL_NUM = {"type": ["number", "null"]}
PHOTO_KINDS = ("meal", "body", "inbox")

TOOLS: list[dict] = [
    {"name": "get_profile", "description": "Perfil del usuario: datos, objetivo, experiencia, horario, lesiones, "
     "perfiles de equipo y programa activo con su rotación.", "input_schema": _obj({})},
    {"name": "get_today", "description": "Plan de hoy (ejercicios con sets, rango y peso objetivo, ids de ítems) y la "
     "sesión activa si existe, con los sets hechos.", "input_schema": _obj({})},
    {"name": "get_recent_sessions", "description": "Sesiones recientes compactas: fecha, enfoque, ejercicios con "
     "sets × reps × kg y RPE. `muscle` filtra por músculo principal (chest, lats, quads, ...).",
     "input_schema": _obj({"days": NUL_INT, "muscle": NUL_STR})},
    {"name": "get_exercise_history", "description": "Historial de un ejercicio: últimos sets, tendencia de e1RM y "
     "récords.", "input_schema": _obj({"exercise_id": {"type": "string"}, "limit": NUL_INT})},
    {"name": "search_exercises", "description": "Busca en el catálogo por texto (español o inglés), músculo o "
     "perfil de equipo. Devuelve ids para usar en otras tools.",
     "input_schema": _obj({"query": NUL_STR, "muscle": NUL_STR, "equipment_profile_id": NUL_INT, "limit": NUL_INT})},
    {"name": "find_alternatives", "description": "Los mejores sustitutos (ranking determinista) para un ítem del plan "
     "de hoy. reason: busy | no_equipment | pain | preference.",
     "input_schema": _obj({"planned_item_id": {"type": "integer"}, "reason": {"type": "string",
                           "enum": ["busy", "no_equipment", "pain", "preference"]}})},
    {"name": "get_metrics", "description": "Métricas de entrenamiento: sets duros por músculo esta semana contra la "
     "meta 10–20, tonelaje, constancia de 12 semanas y récords recientes.", "input_schema": _obj({})},
    {"name": "get_labs", "description": "Exámenes de sangre: último valor por marcador con su rango estándar, meta "
     "del usuario y estado. `keys` filtra (p. ej. ldl_c, glucose_fasting); vacío = resumen.",
     "input_schema": _obj({"keys": {"type": ["array", "null"], "items": {"type": "string"}}})},
    {"name": "get_body_metrics", "description": "Serie de peso corporal (kg) y otras medidas.",
     "input_schema": _obj({"kind": NUL_STR})},
    {"name": "swap_exercise", "description": "Cambia el ejercicio de un ítem del plan de hoy por otro del catálogo "
     "(usa find_alternatives antes). El peso objetivo lo recalcula el sistema.",
     "input_schema": _obj({"planned_item_id": {"type": "integer"}, "new_exercise_id": {"type": "string"},
                           "reason": {"type": "string"}})},
    {"name": "log_set", "description": "Registra sets que el usuario dice que hizo (en lenguaje libre, no como "
     "comando) en el entreno de hoy: en el ejercicio actual, o en `exercise_id` (si no estaba en el plan, se agrega "
     "solo; si el entreno ya terminó, se suma a él y `exercise_id` es obligatorio). No pide confirmación. "
     "weight_kg por mancuerna si son mancuernas. Si no te dijo las reps o el peso, pregunta: no los inventes.",
     "input_schema": _obj({"sets": {"type": "array", "items": _obj({"reps": {"type": "integer"},
                           "weight_kg": NUL_NUM, "rir": NUL_NUM})}, "exercise_id": NUL_STR})},
    {"name": "delete_last_set", "description": "Borra el último set registrado de la sesión activa.",
     "input_schema": _obj({})},
    {"name": "log_body_weight", "description": "Registra el peso corporal de hoy en kg.",
     "input_schema": _obj({"weight_kg": {"type": "number"}})},
]
DATE = {"type": "string"}  # YYYY-MM-DD (said in each tool's description: hints in a strict schema cost grammar)
PLAN_ITEM = _obj({"exercise": {"type": "string"}, "sets": {"type": "integer"},
                  "reps": {"type": ["array", "null"], "items": {"type": "integer"}}, "rir": NUL_INT,
                  "weight_kg": NUL_NUM, "minutes": {"type": ["array", "null"], "items": {"type": "number"}},
                  "note": NUL_STR})
# plain numbers, 0 = not given: a nullable type counts against the API's strict union limit (16)
CARDIO = _obj({"level": {"type": "number"}, "speed_kmh": {"type": "number"}, "incline_pct": {"type": "number"},
               "steps": {"type": "integer"}, "distance_km": {"type": "number"}})
TOOLS += [
    {"name": "log_cardio", "description": "Registra cardio hecho (minutos y detalles de la máquina) en el entreno "
     "de hoy: en `exercise_id` (la máquina; si no estaba en el plan, se agrega sola; si el entreno ya terminó, se "
     "suma a él) o en el actual. En `details`, 0 = no lo dijo. No pide confirmación.",
     "input_schema": _obj({"minutes": {"type": "number"}, "exercise_id": NUL_STR, "details": CARDIO})},
    {"name": "put_day_plan", "description": "Escribe el plan de un día (date YYYY-MM-DD, hoy o futuro) con exactamente estos "
     "ejercicios; reemplaza un plan no empezado de ese día. Cada ítem: ejercicio (id del catálogo), series, reps "
     "[min, max] o null, RIR, kg (null = el sistema propone por progresión), minutes [min, max] para cardio, y una "
     "nota con la evidencia (última vez, por qué sube). No mueve la rotación del programa.",
     "input_schema": _obj({"date": DATE, "focus": {"type": "string"}, "items": {"type": "array", "items": PLAN_ITEM},
                           "rationale": NUL_STR})},
    {"name": "move_plan", "description": "Mueve el plan no empezado de un día a otro (from/to YYYY-MM-DD, hoy o futuro) con todo: "
     "ejercicios, notas, cargas y día del programa. El día de origen queda de descanso; si el destino tenía un plan "
     "no empezado, se reemplaza.", "input_schema": _obj({"from": DATE, "to": DATE})},
    {"name": "rest_day", "description": "Marca un día (YYYY-MM-DD) como descanso: si tiene plan sin empezar se salta; si aún no "
     "tiene, se marca para que el mensaje de la mañana no mande plan.", "input_schema": _obj({"date": DATE})},
    {"name": "add_exercise", "description": "Agrega un ejercicio del catálogo al plan de hoy (antes o durante el "
     "entreno), con un peso objetivo opcional en kg (`weight_kg`, 0 = sin peso; p. ej. «agrégame esta máquina con "
     "40 kg») y, si es cardio, `minutes` (0 = 20–25). Usa search_exercises antes para el id.",
     "input_schema": _obj({"exercise_id": {"type": "string"}, "weight_kg": {"type": "number"},
                           "minutes": {"type": "number"}})},
    {"name": "remove_exercise", "description": "Quita un ejercicio del plan de hoy (durante el entreno queda como "
     "saltado; no si ya tiene series).", "input_schema": _obj({"planned_item_id": {"type": "integer"}})},
    {"name": "move_exercise", "description": "Sube o baja un ejercicio en el orden del plan de hoy.",
     "input_schema": _obj({"planned_item_id": {"type": "integer"},
                           "direction": {"type": "string", "enum": ["up", "down"]}})},
    {"name": "finish_exercise", "description": "Da por terminado un ejercicio del entreno en curso con las series "
     "que tenga.", "input_schema": _obj({"planned_item_id": {"type": "integer"}})},
    {"name": "get_context", "description": "Todo lo que un coach necesita para planificar un día, en un JSON: perfil, "
     "equipo, programa y próximo día, recuperación por músculo, series duras de los últimos 7 días contra la meta, "
     "ejercicios con su mejor serie, sesiones recientes serie por serie, planes de los próximos días, la sesión del "
     "día y datos del wearable. Grande: úsalo para planificar o revisar, no para preguntas simples.",
     "input_schema": _obj({"days": NUL_INT, "date": NUL_STR})},
    {"name": "get_plans", "description": "Planes de un rango de fechas (máx. 120 días): estado, enfoque y cada "
     "ítem con id, ejercicio, series, reps, kg, RIR y nota.", "input_schema": _obj({"from": DATE, "to": DATE})},
    {"name": "get_wearable_days", "description": "Valores diarios del wearable (WHOOP) en un rango (máx. 400 días): "
     "recuperación, VFC, pulso en reposo, sueño y sus fases, esfuerzo, calorías, zonas. `kinds` filtra.",
     "input_schema": _obj({"from": DATE, "to": DATE,
                           "kinds": {"type": ["array", "null"], "items": {"type": "string"}}})},
    {"name": "get_activities", "description": "Actividades que registró el wearable en un rango: deporte, hora, "
     "minutos, esfuerzo, pulso promedio y máximo, calorías, distancia y minutos por zona; más totales por deporte.",
     "input_schema": _obj({"from": DATE, "to": DATE, "sport": NUL_STR})},
    {"name": "get_rest_summary", "description": "Resumen de descanso del wearable: últimos 7 días contra los 60 "
     "anteriores, anoche contra la noche anterior, días con señales de enfermedad y distribución de noches.",
     "input_schema": _obj({"rango": {"type": "string", "enum": ["7d", "30d", "90d", "1a", "todo"]}})},
    {"name": "get_composition", "description": "Recomposición de la báscula: grasa y masa magra en kg, su cambio y "
     "el veredicto en el rango, más los últimos 10 pesajes con grasa.", "input_schema": _obj({"days": NUL_INT})},
]


TOOLS += [
    {"name": "file_photo", "description": "Archiva una foto que llegó por WhatsApp (la ves como «[foto #N]»): "
     "`meal` (comida, mejor con set_meal_estimate), `body` (foto de progreso del cuerpo; `pose` front/side/back si "
     "se ve) o `inbox` (sin clasificar: una máquina, una etiqueta, algo que no es comida ni progreso).",
     "input_schema": _obj({"photo_id": {"type": "integer"}, "kind": {"type": "string", "enum": list(PHOTO_KINDS)},
                           "pose": {"type": "string", "enum": ["front", "side", "back", ""],
                                    "description": "solo con body; \"\" = no se sabe"},
                           "note": {"type": "string", "description": "nota corta; \"\" = no cambiarla"}})},
    {"name": "set_meal_estimate", "description": "Estima una comida de una foto y la guarda como comida (cuenta en "
     "Nutrición): nota 0–10 con etiqueta corta (desayuno, almuerzo…), el plato, kcal y gramos de proteína, "
     "carbohidrato y grasa, qué está bien y qué mejorar. Úsala para toda foto de comida salvo que la persona diga "
     "otra cosa, y otra vez para corregir (p. ej. «eran 200 g, no 150»). `day` \"\" = el día de la foto; otra "
     "fecha (hasta 7 días atrás) si la persona dice que fue otro día. Devuelve los totales del día y las metas.",
     "input_schema": _obj({"photo_id": {"type": "integer"},
                           "day": {"type": "string", "description": "YYYY-MM-DD; \"\" = el día de la foto"},
                           "score": {"type": "number"}, "label": {"type": "string"}, "dish": {"type": "string"},
                           "kcal": {"type": "integer"}, "protein_g": {"type": "integer"},
                           "carbs_g": {"type": "integer"}, "fat_g": {"type": "integer"},
                           "good": {"type": "string"}, "improve": {"type": "string"}})},
    {"name": "get_meals", "description": "Las comidas de un día (null = hoy): id de foto, hora y análisis, más los "
     "totales del día contra las metas. Para corregir una comida anterior o decir cómo va el día.",
     "input_schema": _obj({"day": {"type": ["string", "null"], "description": "YYYY-MM-DD"}})},
]


def _ex_brief(ex: Exercise) -> dict:
    return {"id": ex.id, "name": ex.display_name, "name_es": ex.name_es, "name_en": ex.name_en,
            "muscle": ex.primary_muscle, "equipment": ex.equipment_tag, "pattern": ex.movement_pattern,
            "station": ex.station}


def get_profile(db: Session, _a: dict) -> dict:
    p = body.get_profile(db)
    prog = tr.active_program(db)
    w = body.latest_metric(db)
    return {
        "sex": p.sex, "age": body.age(p), "height_cm": p.height_cm, "weight_kg": w.value if w else None,
        "experience": p.experience, "goal": p.primary_goal, "goal_notes": p.goal_notes,
        "days_per_week": p.days_per_week, "session_minutes": p.session_minutes, "schedule": p.schedule,
        "injuries": body.active_injuries(p), "coach_notes": p.coach_notes,
        "equipment_profiles": [{"id": e.id, "name": e.name, "tags": e.tags} for e in body.equipment_profiles(db)],
        "program": {"name": prog.name, "days": [d.name for d in prog.days], "next_day_idx": prog.rotation_idx}
        if prog else None,
    }


def get_today(db: Session, _a: dict) -> dict:
    plan = tr.plan_for(db, local_today())
    ws = tr.active_session(db)
    out: dict[str, Any] = {"date": local_today().isoformat(), "plan": None, "active_session": None}
    if plan:
        out["plan"] = {"focus": plan.focus_label, "status": plan.status, "rationale": plan.rationale,
                       "items": [{"planned_item_id": i.id, **_ex_brief(i.exercise), "sets": i.sets,
                                  "reps": f"{i.rep_min}-{i.rep_max}", "target_kg": i.target_weight_kg,
                                  "target_rir": i.target_rir, "status": i.status} for i in plan.items]}
    if ws:
        cur = tr.current_item(db, ws)
        out["active_session"] = {"state": ws.state, "current_planned_item_id": cur.id if cur else None,
                                 "sets": [{"exercise": s.exercise.display_name, "reps": s.reps, "kg": s.weight_kg,
                                           "rir": s.rir} for s in ws.sets]}
    return out


def get_recent_sessions(db: Session, a: dict) -> list[dict]:
    days = min(max(int(a.get("days") or 14), 1), 90)
    since = local_today() - timedelta(days=days)
    out = []
    for ws in db.scalars(select(WorkoutSession).where(WorkoutSession.date >= since).order_by(WorkoutSession.date)):
        by_ex: dict[str, list[str]] = {}
        for s in ws.sets:
            if a.get("muscle") and s.exercise.primary_muscle != a["muscle"]:
                continue
            by_ex.setdefault(s.exercise.display_name, []).append(f"{s.reps}x{s.weight_kg or 'bw'}")
        out.append({"date": ws.date.isoformat(), "focus": ws.planned.focus_label if ws.planned else None,
                    "rpe": ws.session_rpe, "exercises": by_ex})
    return out


def get_exercise_history(db: Session, a: dict) -> dict:
    ex = db.get(Exercise, a["exercise_id"])
    if not ex:
        raise ToolError(_("ejercicio no encontrado"))
    limit = min(max(int(a.get("limit") or 30), 1), 100)
    rows = db.scalars(select(WorkoutSet).join(WorkoutSession).where(WorkoutSet.exercise_id == ex.id)
                      .order_by(WorkoutSession.date.desc(), WorkoutSet.id).limit(limit)).all()
    from ..training.metrics import e1rm_series

    return {"exercise": _ex_brief(ex),
            "sets": [{"date": s.session.date.isoformat(), "reps": s.reps, "kg": s.weight_kg, "rir": s.rir,
                      "e1rm": round(s.e1rm_kg, 1) if s.e1rm_kg else None, "prs": s.pr_flags} for s in rows],
            "e1rm_trend": [(d.isoformat(), round(v, 1)) for d, v in e1rm_series(db, ex.id)][-12:]}


def search_exercises(db: Session, a: dict) -> list[dict]:
    from ..catalog.service import search_loose

    tags = None
    if a.get("equipment_profile_id"):
        ep = db.get(EquipmentProfile, a["equipment_profile_id"])
        tags = set(ep.tags) if ep else None
    limit = min(max(int(a.get("limit") or 10), 1), 25)
    rows = search_loose(db, a.get("query") or "", muscle=a.get("muscle"), profile_tags=tags, limit=limit)
    return [_ex_brief(e) for e in rows]


def _today_item(db: Session, item_id: int) -> PlannedItem:
    item = db.get(PlannedItem, item_id)
    if not item or item.session.date != local_today():
        raise ToolError(_("ese ítem no es del plan de hoy"))
    return item


def find_alternatives(db: Session, a: dict) -> list[dict]:
    item = _today_item(db, int(a["planned_item_id"]))
    return [{**_ex_brief(e), "score": round(s, 1)} for e, s in tr.alternatives(db, tr.active_session(db), item)]


def get_metrics(db: Session, _a: dict) -> dict:
    from ..training import metrics as m

    today = local_today()
    week_start = today - timedelta(days=today.weekday())
    prof = body.get_profile(db)
    cons = m.consistency(db, weeks=12, target_per_week=prof.days_per_week)
    cons["days"] = {d.isoformat(): n for d, n in cons["days"].items()}  # json.dumps rejects date keys
    return {"week_start": week_start.isoformat(),
            "hard_sets_by_muscle": {k: round(v, 1) for k, v in m.weekly_hard_sets_by_muscle(db, week_start).items()},
            "consistency": cons,
            "recent_prs": m.recent_prs(db, 10)}


def get_labs(db: Session, a: dict) -> Any:
    from ..labs import service as labs

    prof = body.get_profile(db)
    data = labs.overview(db, prof.sex, prof.birth_date)
    keys = set(a.get("keys") or [])
    return json.loads(json.dumps(_filter_labs(data, keys), default=str))


def _filter_labs(data: Any, keys: set[str]) -> Any:
    if not keys:
        return data
    if isinstance(data, dict):
        if data.get("key") in keys:
            return data
        out = {k: _filter_labs(v, keys) for k, v in data.items()}
        return {k: v for k, v in out.items() if v not in (None, [], {})}
    if isinstance(data, list):
        return [x for x in (_filter_labs(v, keys) for v in data) if x not in (None, [], {})]
    return None


def get_body_metrics(db: Session, a: dict) -> list[dict]:
    kind = a.get("kind") or "weight_kg"
    return [{"date": m.measured_on.isoformat(), "value": m.value} for m in body.metric_series(db, kind, 120)]


def swap_exercise(db: Session, a: dict) -> dict:
    item = _today_item(db, int(a["planned_item_id"]))
    ex = db.get(Exercise, a["new_exercise_id"])
    if not ex or not ex.enabled:
        raise ToolError(_("ejercicio no encontrado o deshabilitado"))
    ep = db.get(EquipmentProfile, item.session.equipment_profile_id) if item.session.equipment_profile_id else None
    from ..training.substitution import eligible

    if ep and not eligible(ex, set(ep.tags)):
        raise ToolError(_("{name} no es posible con el equipo de {place}", name=ex.display_name, place=body.equipment_name(ep)))
    tr.swap_item(db, tr.active_session(db), item, ex, (a.get("reason") or "coach")[:32], actor=ACTOR.get())
    return {"ok": True, "item": item.id, "exercise": _ex_brief(ex), "target_kg": item.target_weight_kg}


def log_set(db: Session, a: dict) -> dict:
    from ..wa.parser import SetEntry

    ws = _today_workout(db)
    item = None
    if ws.state in tr.ACTIVE_STATES:
        item = _live_item_for(db, ws, a.get("exercise_id")) if a.get("exercise_id") else tr.current_item(db, ws)
        if not item:
            raise ToolError(_("no hay ejercicio actual"))
    elif not a.get("exercise_id"):
        raise ToolError(_("el entreno de hoy ya terminó: di qué ejercicio"))
    entries = []
    for s in a.get("sets") or []:
        reps, kg, rir = s.get("reps"), s.get("weight_kg"), s.get("rir")
        if not (isinstance(reps, int) and 1 <= reps <= 100) or (kg is not None and not 0 <= kg <= 500) or (
                rir is not None and not 0 <= rir <= 10):
            raise ToolError(_("set fuera de rango: {set}", set=s))
        entries.append(SetEntry(reps=reps, weight_kg=kg, rir=rir))
    if not entries or len(entries) > 10:
        raise ToolError(_("entre 1 y 10 sets"))
    if item is None:  # today's workout already closed: append, as the web's "add a forgotten set" does
        ex_id = str(a["exercise_id"])
        out = [_service(lambda e=e: tr.add_set(db, ws, ex_id, e.reps, e.weight_kg, e.rir, actor=ACTOR.get()))
               for e in entries]
        return {"ok": True, "logged": [{"set": s.set_idx, "reps": s.reps, "kg": s.weight_kg} for s in out],
                "exercise": out[0].exercise.display_name, "workout": "closed"}
    out = tr.log_sets(db, ws, item, entries, raw_text="(coach)", actor=ACTOR.get())
    return {"ok": True, "logged": [{"set": s.set_idx, "reps": s.reps, "kg": s.weight_kg} for s in out],
            "exercise": item.exercise.display_name}


def delete_last_set(db: Session, _a: dict) -> dict:
    ws = tr.active_session(db)
    if not ws:
        raise ToolError(_("no hay sesión activa"))
    last = tr.undo_last_set(db, ws, actor=ACTOR.get())
    return {"ok": bool(last)}


def log_body_weight(db: Session, a: dict) -> dict:
    try:
        m = body.log_metric(db, "weight_kg", float(a["weight_kg"]), source="coach")
    except ValueError as e:
        raise ToolError(str(e)) from e
    return {"ok": True, "date": m.measured_on.isoformat(), "kg": m.value}


def _day(value: Any, field: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except ValueError as e:
        raise ToolError(_("fecha inválida en {field}: {value}", field=field, value=value)) from e


def _range(a: dict, max_days: int) -> tuple[date, date]:
    start, end = _day(a.get("from"), "from"), _day(a.get("to"), "to")
    if end < start:
        raise ToolError(_("el rango termina antes de empezar"))
    if (end - start).days >= max_days:
        raise ToolError(_("rango demasiado largo: máximo {n} días", n=max_days))
    return start, end


def get_context(db: Session, a: dict) -> dict:
    from .context import build

    on = _day(a["date"], "date") if a.get("date") else None
    return build(db, days=min(int(a.get("days") or 42), 120), on=on)


def get_plans(db: Session, a: dict) -> list[dict]:
    from ..core.models import PlannedSession

    start, end = _range(a, 120)
    plans = db.scalars(select(PlannedSession).where(PlannedSession.date >= start, PlannedSession.date <= end,
                                                    PlannedSession.status != "replaced")
                       .order_by(PlannedSession.date, PlannedSession.id))
    return [{"id": p.id, "date": p.date.isoformat(), "status": p.status, "focus": p.focus_label,
             "items": [{"id": it.id, "exercise_id": it.exercise_id, "name": it.exercise.display_name,
                        "sets": it.sets, "reps": [it.rep_min, it.rep_max], "kg": it.target_weight_kg,
                        "rir": it.target_rir, "minutes": (it.slot or {}).get("duration_min"),
                        "status": it.status, "note": it.target_note}
                       for it in sorted(p.items, key=lambda i: i.order_idx)]} for p in plans]


def get_wearable_days(db: Session, a: dict) -> dict:
    from ..body import readiness

    start, end = _range(a, 400)
    src = readiness.source(db)
    if src is None:
        return {"source": None, "days": {}}
    kinds = set(a.get("kinds") or [])
    rows = readiness.rows_between(db, src, start, end)
    return {"source": src, "days": {d.isoformat(): {k: v for k, v in vals.items() if not kinds or k in kinds}
                                    for d, vals in sorted(rows.items())}}


def get_activities(db: Session, a: dict) -> dict:
    from ..body import activities, readiness
    from ..core.timeutil import to_local

    start, end = _range(a, 400)
    src = readiness.source(db)
    if src is None:
        return {"totals": [], "items": []}
    acts = [x for x in activities.listing(db, src, start, a.get("sport") or None) if x.local_date <= end]
    return {"totals": activities.totals(acts),
            "items": [{"id": x.id, "date": x.local_date.isoformat(), "start": to_local(x.started_at).strftime("%H:%M"),
                       "sport": x.sport, "label": activities.sport_label(x.sport),
                       "minutes": round(activities.minutes(x)), "strain": x.strain, "avg_hr": x.avg_hr,
                       "max_hr": x.max_hr, "kcal": x.kcal,
                       "km": round(x.distance_m / 1000, 2) if x.distance_m else None, "zones_min": x.zones_min}
                      for x in acts[:300]]}


def get_rest_summary(db: Session, a: dict) -> dict:
    from ..body import rest

    rango = a.get("rango") or "30d"
    if rango not in rest.RANGES:
        raise ToolError(_("rango desconocido: {r}", r=rango))
    data = rest.build(db, local_today(), rango)
    return {k: v for k, v in data.items() if k != "charts"}


def get_composition(db: Session, a: dict) -> dict:
    from ..body import composition as comp

    days = a.get("days")
    pts = comp.points(db, local_today() - timedelta(days=int(days)) if days else None)
    return {**comp.summary(pts), "points": [{"date": p.on.isoformat(), "weight_kg": p.weight,
                                             "fat_kg": round(p.fat_kg, 2), "lean_kg": round(p.lean_kg, 2)}
                                            for p in pts[-10:]]}


def _live_item_for(db: Session, ws: WorkoutSession, exercise_id: str) -> PlannedItem:
    """The item of today's live plan with this exercise; one the person did but wasn't planned joins the plan
    (a record of what happened, so it needs no confirmation; cardio comes in minutes)."""
    from ..training import assist

    for it in ws.planned.items if ws.planned else []:
        if it.exercise_id == exercise_id:
            return it
    if ws.planned is None:
        raise ToolError(_("{id} no está en el plan de hoy", id=exercise_id))
    return _service(lambda: assist.add(db, ws.planned, exercise_id=exercise_id))


def _today_workout(db: Session) -> WorkoutSession:
    ws = tr.today_session(db)
    if not ws:
        raise ToolError(_("no hay sesión activa"))
    return ws


def _need_live(db: Session) -> WorkoutSession:
    ws = tr.active_session(db)
    if not ws:
        raise ToolError(_("no hay sesión activa"))
    return ws


def _today_plan(db: Session):
    plan = tr.plan_for(db, local_today())
    if plan is None:
        raise ToolError(_("hoy no hay plan"))
    return plan


def _service(fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except (ValueError, LookupError) as e:
        raise ToolError(str(e)) from e


def log_cardio(db: Session, a: dict) -> dict:
    from ..training import assist

    minutes = float(a.get("minutes") or 0)
    if not 1 <= minutes <= 300:
        raise ToolError(_("minutos fuera de rango: {n}", n=minutes))
    details = {k: v for k, v in (a.get("details") or {}).items() if v}  # 0 (or null): not given
    ws = _today_workout(db)
    if ws.state not in tr.ACTIVE_STATES:  # today's workout already closed: append to it
        if not a.get("exercise_id"):
            raise ToolError(_("el entreno de hoy ya terminó: di qué ejercicio"))
        extra = {k: v for k, v in details.items() if k in assist.CARDIO_FIELDS and v is not None} or None
        st = _service(lambda: tr.add_set(db, ws, str(a["exercise_id"]), None, None, None, actor=ACTOR.get(),
                                         duration_s=int(minutes * 60), extra=extra))
        return {"ok": True, "exercise": st.exercise.display_name, "minutes": minutes, "workout": "closed"}
    item = _live_item_for(db, ws, a["exercise_id"]) if a.get("exercise_id") else tr.current_item(db, ws)
    if item is None:
        raise ToolError(_("no hay ejercicio actual"))
    _service(lambda: assist.log_cardio(db, ws, item, minutes, details, actor=ACTOR.get(), raw_text="(coach)"))
    return {"ok": True, "exercise": item.exercise.display_name, "minutes": minutes}


def _plan_items(items: list[dict]) -> list[dict]:
    out = []
    for it in items or []:
        spec = {"exercise": it["exercise"], "sets": it.get("sets") or 3}
        for k in ("reps", "rir", "weight_kg", "minutes", "note"):
            if it.get(k) is not None:
                spec[k] = it[k]
        out.append(spec)
    return out


def put_day_plan(db: Session, a: dict) -> dict:
    d = _day(a.get("date"), "date")
    if d < local_today():
        raise ToolError(_("no escribo planes de días que ya pasaron"))
    summary = summarize(db, "put_day_plan", a)
    plan = _service(lambda: tr.put_custom_plan(db, d, (a.get("focus") or "Plan")[:80], _plan_items(a.get("items")),
                                                rationale=a.get("rationale"), actor=ACTOR.get()))
    return {"ok": True, "plan_id": plan.id, "summary": summary}


def move_plan(db: Session, a: dict) -> dict:
    summary = summarize(db, "move_plan", a)
    src, dst = _day(a.get("from"), "from"), _day(a.get("to"), "to")
    plan = _service(lambda: tr.move_plan(db, src, dst, actor=ACTOR.get()))
    return {"ok": True, "plan_id": plan.id, "summary": summary}


def rest_day(db: Session, a: dict) -> dict:
    summary = summarize(db, "rest_day", a)
    d = _day(a.get("date"), "date")
    _service(lambda: tr.rest_day(db, d, actor=ACTOR.get()))
    return {"ok": True, "summary": summary}


def add_exercise(db: Session, a: dict) -> dict:
    from ..training import assist

    kg = a.get("weight_kg") or None  # 0 (the strict schema's "none") or null: no target weight
    if kg is not None and (isinstance(kg, bool) or not isinstance(kg, int | float) or not 0 < kg <= 500):
        raise ToolError(_("peso fuera de rango: {kg}", kg=kg))
    minutes = a.get("minutes") or None  # 0 or null: the default 20–25
    if minutes is not None:
        if isinstance(minutes, bool) or not isinstance(minutes, int | float) or not 1 <= minutes <= 300:
            raise ToolError(_("minutos fuera de rango: {n}", n=minutes))
        ex = db.get(Exercise, str(a.get("exercise_id")))
        if ex is not None and not wk.is_cardio(ex):
            raise ToolError(_("los minutos son solo para cardio"))
        minutes = round(minutes)
    summary = summarize(db, "add_exercise", a)
    plan = _today_plan(db)
    item = _service(lambda: assist.add(db, plan, exercise_id=str(a.get("exercise_id")), minutes=minutes))
    if kg is not None:
        item.target_weight_kg = float(kg)
    return {"ok": True, "planned_item_id": item.id, "summary": summary}


MAX_MEAL_TEXT = 300
MEAL_DAYS_BACK = 7


def _photo(db: Session, a: dict):
    from ..core.models import ProgressPhoto

    pid = a.get("photo_id")  # not a strict tool: "12" is read as 12, anything else finds no photo
    pid = int(pid) if isinstance(pid, str) and pid.strip().isdigit() else pid
    ph = db.get(ProgressPhoto, pid) if isinstance(pid, int) and not isinstance(pid, bool) else None
    if ph is None:
        raise ToolError(_("no existe la foto {id}", id=a.get("photo_id")))
    return ph


def _meal_day(db: Session, day: date) -> dict:
    from ..body import nutrition

    intake = nutrition.days(db, day, day)[0]
    t = nutrition.targets(db, day)
    return {"day_totals": {"meals": intake.meals, "kcal": intake.kcal, "protein_g": intake.protein_g,
                           "carbs_g": intake.carbs_g, "fat_g": intake.fat_g},
            "targets": ({"kcal": t.kcal, "protein_g": t.protein_g, "carbs_g": t.carbs_g, "fat_g": t.fat_g}
                        if t else None)}


def file_photo(db: Session, a: dict) -> dict:
    from ..body import photos

    ph = _photo(db, a)
    if ph.source != "wa" and ph.kind != "inbox":  # a photo uploaded on the web keeps the kind it was given
        raise ToolError(_("la foto {id} se subió en la web: se clasifica allá", id=ph.id))
    kind, pose = a.get("kind"), a.get("pose") or None
    if kind not in PHOTO_KINDS:
        raise ToolError(_("tipo de foto no válido: {kind}", kind=kind))
    if pose is not None and (kind != "body" or pose not in photos.POSES):
        raise ToolError(_("pose no válida: {pose} (front, side, back o null, solo con body)", pose=pose))
    photos.update(db, ph, kind=kind, pose=pose if kind == "body" else "")  # body + null keeps a known pose
    if a.get("note"):
        ph.note = str(a["note"]).strip()[:500] or None
    return {"ok": True, "photo_id": ph.id, "kind": ph.kind}


def set_meal_estimate(db: Session, a: dict) -> dict:
    from ..body import photos

    ph = _photo(db, a)
    if ph.source != "wa" and ph.kind == "body":  # a web progress photo never turns into a meal by chat
        raise ToolError(_("la foto {id} se subió en la web: se clasifica allá", id=ph.id))
    day = ph.taken_on
    if a.get("day"):  # moving it: up to 7 days back; correcting it in place works at any age
        day = _day(a.get("day"), "day")
        if day > local_today() or day < local_today() - timedelta(days=MEAL_DAYS_BACK):
            raise ToolError(_("día fuera de rango: {day}", day=day.isoformat()))
    nums = {"score": (0, 10), "kcal": (0, 5000), "protein_g": (0, 500), "carbs_g": (0, 500), "fat_g": (0, 500)}
    for k, (lo, hi) in nums.items():
        v = a.get(k)
        if not isinstance(v, int | float) or isinstance(v, bool) or not lo <= v <= hi:
            raise ToolError(_("{field} fuera de rango: {value}", field=k, value=v))
    texts = {k: str(a.get(k) or "").strip() for k in ("label", "dish", "good", "improve")}
    if any(len(v) > MAX_MEAL_TEXT for v in texts.values()) or not texts["dish"]:
        raise ToolError(_("texto de la comida vacío o demasiado largo"))
    analysis = photos.format_estimate(score=a["score"], kcal=int(a["kcal"]), protein_g=int(a["protein_g"]),
                                      carbs_g=int(a["carbs_g"]), fat_g=int(a["fat_g"]), **texts)
    photos.update(db, ph, kind="meal", analysis=analysis)
    ph.taken_on = day
    db.flush()
    return {"ok": True, "photo_id": ph.id, "day": day.isoformat(), "analysis": ph.analysis, **_meal_day(db, day)}


def get_meals(db: Session, a: dict) -> dict:
    from ..core.models import ProgressPhoto
    from ..core.timeutil import to_local

    day = _day(a.get("day"), "day") if a.get("day") else local_today()
    rows = db.scalars(select(ProgressPhoto).where(ProgressPhoto.kind == "meal", ProgressPhoto.taken_on == day)
                      .order_by(ProgressPhoto.created_at, ProgressPhoto.id)).all()
    meals = [{"photo_id": ph.id, "time": to_local(ph.created_at).strftime("%H:%M") if ph.created_at else None,
              "analysis": ph.analysis} for ph in rows]
    return {"day": day.isoformat(), "meals": meals, **_meal_day(db, day)}


def remove_exercise(db: Session, a: dict) -> dict:
    from ..training import assist

    summary = summarize(db, "remove_exercise", a)
    item = _today_item(db, int(a["planned_item_id"]))
    _service(lambda: assist.remove(db, item))
    return {"ok": True, "summary": summary}


def move_exercise(db: Session, a: dict) -> dict:
    from ..training import assist

    summary = summarize(db, "move_exercise", a)
    item = _today_item(db, int(a["planned_item_id"]))
    _service(lambda: assist.move(db, item, -1 if a.get("direction") == "up" else 1))
    return {"ok": True, "summary": summary}


def finish_exercise(db: Session, a: dict) -> dict:
    from ..training import assist

    summary = summarize(db, "finish_exercise", a)
    ws = _need_live(db)
    item = _today_item(db, int(a["planned_item_id"]))
    _service(lambda: assist.finish_item(db, ws, item))
    return {"ok": True, "summary": summary}


def summarize(db: Session, name: str, a: dict) -> str:
    """One line a person can say yes or no to (used for proposals and as the result of a change)."""
    from ..core.timeutil import fmt_date

    def day(key: str) -> str:
        try:
            return fmt_date(date.fromisoformat(str(a.get(key))))
        except ValueError:
            return str(a.get(key))

    def item_name() -> str:
        it = db.get(PlannedItem, int(a.get("planned_item_id") or 0))
        return it.exercise.display_name if it else str(a.get("planned_item_id"))

    def ex_name(key: str) -> str:
        ex = db.get(Exercise, str(a.get(key)))
        return ex.display_name if ex else str(a.get(key))

    if name == "move_plan":
        try:
            moving = tr.plan_for(db, date.fromisoformat(str(a.get("from"))))
        except ValueError:
            moving = None
        what = _(moving.focus_label) if moving is not None else "—"
        text = _("Mover «{focus}» del {src} al {dst}", focus=what, src=day("from"), dst=day("to"))
        try:
            target = tr.plan_for(db, date.fromisoformat(str(a.get("to"))))
        except ValueError:
            target = None
        if target is not None and target.status in ("proposed", "accepted"):
            text += " " + _("(reemplaza «{focus}»)", focus=_(target.focus_label))
        return text + " " + _("y dejar el {src} de descanso", src=day("from"))
    if name == "rest_day":
        return _("Dejar el {day} de descanso", day=day("date"))
    if name == "put_day_plan":
        return _("Plan del {day}: {focus}, {n} ejercicios", day=day("date"), focus=a.get("focus") or "",
                 n=len(a.get("items") or []))
    if name == "add_exercise":
        if a.get("minutes"):
            return _("Agregar {name} al plan de hoy, {m} min", name=ex_name("exercise_id"),
                     m=f"{a['minutes']:g}")
        if a.get("weight_kg"):
            return _("Agregar {name} al plan de hoy con {kg} kg", name=ex_name("exercise_id"),
                     kg=f"{a['weight_kg']:g}")
        return _("Agregar {name} al plan de hoy", name=ex_name("exercise_id"))
    if name == "remove_exercise":
        return _("Quitar {name} del plan de hoy", name=item_name())
    if name == "move_exercise":
        return (_("Subir {name} en el orden de hoy", name=item_name()) if a.get("direction") == "up"
                else _("Bajar {name} en el orden de hoy", name=item_name()))
    if name == "finish_exercise":
        it = db.get(PlannedItem, int(a.get("planned_item_id") or 0))
        ws = tr.active_session(db)
        n = len(tr.item_sets(ws, it)) if it and ws else 0
        return _("Terminar {name} con {n} series", name=item_name(), n=n)
    if name == "swap_exercise":
        return _("Cambiar {old} por {new}", old=item_name(), new=ex_name("new_exercise_id"))
    return name


HANDLERS: dict[str, Callable[[Session, dict], Any]] = {
    "log_cardio": log_cardio, "put_day_plan": put_day_plan, "move_plan": move_plan, "rest_day": rest_day,
    "add_exercise": add_exercise, "remove_exercise": remove_exercise, "move_exercise": move_exercise,
    "finish_exercise": finish_exercise,
    "get_context": get_context, "get_plans": get_plans, "get_wearable_days": get_wearable_days,
    "get_activities": get_activities, "get_rest_summary": get_rest_summary, "get_composition": get_composition,
    "get_profile": get_profile, "get_today": get_today, "get_recent_sessions": get_recent_sessions,
    "get_exercise_history": get_exercise_history, "search_exercises": search_exercises,
    "find_alternatives": find_alternatives, "get_metrics": get_metrics, "get_labs": get_labs,
    "get_body_metrics": get_body_metrics, "swap_exercise": swap_exercise, "log_set": log_set,
    "delete_last_set": delete_last_set, "log_body_weight": log_body_weight,
    "file_photo": file_photo, "set_meal_estimate": set_meal_estimate, "get_meals": get_meals,
}

# read: no side effects · log: records what the person just did (runs at once) · change: edits plans or the
# live session (from the chats it waits for a yes, see coach/pending.py)
Kind = Literal["read", "log", "change"]
KINDS: dict[str, Kind] = {
    "get_profile": "read", "get_today": "read", "get_recent_sessions": "read", "get_exercise_history": "read",
    "search_exercises": "read", "find_alternatives": "read", "get_metrics": "read", "get_labs": "read",
    "get_body_metrics": "read", "log_set": "log", "delete_last_set": "log", "log_body_weight": "log",
    "swap_exercise": "change", "get_context": "read", "get_plans": "read", "get_wearable_days": "read",
    "get_activities": "read", "get_rest_summary": "read", "get_composition": "read", "log_cardio": "log",
    "put_day_plan": "change", "move_plan": "change", "rest_day": "change", "add_exercise": "change",
    "remove_exercise": "change", "move_exercise": "change", "finish_exercise": "change",
    "file_photo": "log", "set_meal_estimate": "log", "get_meals": "read",
}
# The API takes at most 20 strict tools and compiles their schemas into one grammar it refuses past an unpublished
# size (live 400, 2026-12-19): the writes get the schema guarantee, except the photo tools, which like the reads
# are checked by their handlers (test_strict_tool_schemas_stay_under_the_grammar_budget)
NOT_STRICT = {"file_photo", "set_meal_estimate"}
for t in TOOLS:
    if KINDS[t["name"]] != "read" and t["name"] not in NOT_STRICT:
        t["strict"] = True


def specs(kinds: set[str] | None = None) -> list[dict]:
    """The tool definitions (JSON schemas), optionally only some kinds."""
    return [t for t in TOOLS if kinds is None or KINDS[t["name"]] in kinds]


def run(db: Session, name: str, args: dict, *, actor: str = "llm") -> Any:
    """Run one tool as `actor`. Raises ToolError for an unknown tool or a refused call."""
    fn = HANDLERS.get(name)
    if fn is None:
        raise ToolError(_("tool desconocida: {name}", name=name))
    token = ACTOR.set(actor)
    try:
        out = fn(db, args or {})
    finally:
        ACTOR.reset(token)
    if KINDS.get(name) in ("change", "log"):  # every write through a tool is attributed (llm or mcp)
        from ..core.models import AuditLog

        db.add(AuditLog(actor=actor, tool=f"tool:{name}", entity="coach_tool", entity_id=name[:32],
                        after=json.loads(json.dumps(args or {}, default=str))))
    return out
