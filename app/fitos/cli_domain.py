"""Subcomandos de dominio de `fitos`: catálogo, exámenes, perfil y planes."""

from __future__ import annotations

import sys
from pathlib import Path


def _profile_import(args) -> int:
    from .body.service import import_profile_yaml
    from .core.db import session_scope

    with session_scope() as db:
        p = import_profile_yaml(db, Path(args.path))
        print(f"profile import: sexo={p.sex} nacimiento={p.birth_date} estatura={p.height_cm}")
    return 0


def _plan_put(args) -> int:
    """`fitos plan put plan.yaml`: a hand-made plan for one day (see `training.service.put_custom_plan`)."""
    from datetime import date

    import yaml

    from .core.db import session_scope
    from .training.service import active_program, put_custom_plan

    spec = yaml.safe_load(Path(args.path).read_text(encoding="utf-8"))
    on = spec["date"] if isinstance(spec["date"], date) else date.fromisoformat(str(spec["date"]))
    with session_scope() as db:
        plan = put_custom_plan(db, on, spec.get("focus") or "Custom", spec["items"],
                               equipment_profile_id=spec.get("equipment_profile_id"), rationale=spec.get("rationale"))
        # `program_day: next` (or a day's name): finishing the plan moves the program's rotation like a planned day
        want = spec.get("program_day")
        prog = active_program(db)
        if want and prog and prog.days:
            day = (prog.days[prog.rotation_idx % len(prog.days)] if str(want) == "next"
                   else next((d for d in prog.days if d.name.lower() == str(want).lower()), None))
            if day is None:
                raise SystemExit(f"plan put: no program day {want!r} (days: {', '.join(d.name for d in prog.days)})")
            plan.program_day_id = day.id
        _print_plan(plan)
        if args.dry_run:
            db.rollback()
            print("dry run: nothing saved")
    return 0


def _context(args) -> int:
    """`fitos context`: what a coach needs to plan a day, as JSON (see coach/context.py)."""
    import json
    from datetime import date

    from .coach.context import build
    from .core.db import session_scope

    with session_scope() as db:
        data = build(db, days=args.days, on=date.fromisoformat(args.date) if args.date else None)
        db.rollback()  # read-only, even for defaults it may create
    print(json.dumps(data, ensure_ascii=False, indent=1, default=str))
    return 0


def _plan_show(args) -> int:
    from datetime import date

    from .core.db import session_scope
    from .core.timeutil import local_today
    from .training.service import plan_for

    on = date.fromisoformat(args.date) if args.date else local_today()
    with session_scope() as db:
        plan = plan_for(db, on)
        if plan is None:
            print(f"no plan for {on}")
            return 1
        _print_plan(plan)
    return 0


def _print_plan(plan) -> None:
    from .wa.cards import rep_range, weight_text

    print(f"{plan.date} · {plan.focus_label} · {plan.status} · source={plan.source} · id={plan.id}")
    for n, it in enumerate(plan.items, 1):
        w = weight_text(it.target_weight_kg, it.exercise)
        print(f"{n}. [{it.exercise_id}] {it.exercise.display_name} — {it.sets} × {rep_range(it)}"
              f"{' · ' + w if w else ''} · RIR {it.target_rir}{' · ' + it.target_note if it.target_note else ''}")


def _export(args) -> int:
    from .core.db import session_scope
    from .export import build_zip

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with session_scope() as db:
        out.write_bytes(build_zip(db))
    out.chmod(0o600)
    print(f"export: {out}")
    return 0


def _timelapse(args) -> int:
    """`fitos timelapse --out PATH|-`: the training timelapse GIF (health data: mode 0600, or stdout for `-`,
    which `make timelapse-remote` streams to the machine that ran it). Messages go to stderr."""
    import sys
    import tempfile
    from datetime import date

    from .core.db import session_scope
    from .training import timelapse

    try:
        start = date.fromisoformat(args.start) if args.start else None
        end = date.fromisoformat(args.end) if args.end else None
        with session_scope() as db:
            svgs = timelapse.frames(db, start, end)
        if args.out == "-":
            with tempfile.TemporaryDirectory(prefix="fitos-timelapse-") as tmp:
                sys.stdout.buffer.write(timelapse.render_gif(svgs, Path(tmp) / "t.gif").read_bytes())
                sys.stdout.buffer.flush()
        else:
            timelapse.render_gif(svgs, Path(args.out))
    except (ValueError, RuntimeError) as e:
        print(f"timelapse: {e}", file=sys.stderr)
        return 1
    print(f"timelapse: {len(svgs)} days{'' if args.out == '-' else ' → ' + args.out}", file=sys.stderr)
    return 0


def _tool(args) -> int:
    """`fitos tool NAME [JSON]`: one of the coach's read tools (coach/tools.py) as JSON, e.g. get_rest_summary,
    get_activities, get_labs, get_wearable_days. Read-only: changes go through the chats or `fitos mcp`."""
    import json

    from .coach import tools
    from .core.db import session_scope

    reads = sorted(n for n, k in tools.KINDS.items() if k == "read")
    if args.name not in reads:
        print(f"fitos tool: {args.name!r} is not a read tool; one of: {', '.join(reads)}", file=sys.stderr)
        return 2
    try:
        a = json.loads(args.args) if args.args else {}
    except json.JSONDecodeError as e:
        print(f"fitos tool: arguments are not JSON ({e})", file=sys.stderr)
        return 2
    with session_scope() as db:
        try:
            out = tools.run(db, args.name, a, actor="cli")
        except tools.ToolError as e:
            print(f"fitos tool: {e}", file=sys.stderr)
            return 2
        db.rollback()  # read-only
    print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    return 0


def _photos_list(args) -> int:
    """`fitos photos list`: the photo library as JSON lines (id, date, kind, pose, note, analysed, file)."""
    import json
    from datetime import date

    from sqlalchemy import select

    from .body import photos
    from .core.db import session_scope
    from .core.models import ProgressPhoto

    with session_scope() as db:
        q = select(ProgressPhoto).order_by(ProgressPhoto.taken_on, ProgressPhoto.id)
        if args.kind:
            q = q.where(ProgressPhoto.kind == args.kind)
        if args.since:
            q = q.where(ProgressPhoto.taken_on >= date.fromisoformat(args.since))
        if args.pending:
            q = q.where(ProgressPhoto.analysis.is_(None))
        for ph in db.scalars(q):
            f = photos.file_of(ph)
            print(json.dumps({"id": ph.id, "date": ph.taken_on.isoformat(), "kind": ph.kind, "pose": ph.pose,
                              "note": ph.note, "source": ph.source, "analysed": ph.analysis is not None,
                              "file": str(f) if f else None}, ensure_ascii=False))
    return 0


def _photos_set(args) -> int:
    """`fitos photos set ID`: change a photo's kind or pose, or store its analysis (text, a file, or - for stdin)."""
    import sys

    from .body import photos
    from .core.db import session_scope
    from .core.models import ProgressPhoto

    analysis = args.analysis
    if args.analysis_file:
        analysis = (sys.stdin.read() if args.analysis_file == "-"
                    else Path(args.analysis_file).read_text(encoding="utf-8"))
    with session_scope() as db:
        ph = db.get(ProgressPhoto, args.id)
        if ph is None:
            print(f"no photo {args.id}")
            return 1
        photos.update(db, ph, kind=args.kind, pose=args.pose, analysis=analysis)
        print(f"photo {ph.id}: {ph.kind}{' · ' + ph.pose if ph.pose else ''}"
              f"{' · analysis saved' if ph.analysis else ''}")
    return 0


def register(sub) -> None:
    from .catalog.cli import register as catalog_register
    from .demo import register as demo_register
    from .labs.cli import register as labs_register

    catalog_register(sub)
    labs_register(sub)
    demo_register(sub)
    prof = sub.add_parser("profile").add_subparsers(dest="profile_cmd", required=True)
    imp = prof.add_parser("import")
    imp.add_argument("path")
    imp.set_defaults(fn=_profile_import)
    plan = sub.add_parser("plan").add_subparsers(dest="plan_cmd", required=True)
    put = plan.add_parser("put", help="hand-made plan for one day from a YAML file")
    put.add_argument("path")
    put.add_argument("--dry-run", action="store_true", help="validate and print, save nothing")
    put.set_defaults(fn=_plan_put)
    ctx = sub.add_parser("context", help="what a coach needs to plan a day (JSON)")
    ctx.add_argument("--days", type=int, default=42, help="how many days of sessions (default 42)")
    ctx.add_argument("--date", default="", help="plan for this date (default today)")
    ctx.set_defaults(fn=_context)
    tl = sub.add_parser("tool", help="one of the coach's read tools, as JSON (get_rest_summary, get_labs...)")
    tl.add_argument("name")
    tl.add_argument("args", nargs="?", default="", help="the tool's arguments as a JSON object")
    tl.set_defaults(fn=_tool)
    show = plan.add_parser("show", help="the plan of a day (default today)")
    show.add_argument("date", nargs="?")
    show.set_defaults(fn=_plan_show)
    ph = sub.add_parser("photos", help="body and meal photo library").add_subparsers(dest="photos_cmd",
                                                                                   required=True)
    pl = ph.add_parser("list", help="photos as JSON lines (with the file path, for analysis)")
    pl.add_argument("--kind", choices=["body", "meal", "inbox"])
    pl.add_argument("--since", default="", help="from this date (YYYY-MM-DD)")
    pl.add_argument("--pending", action="store_true", help="only photos without an analysis")
    pl.set_defaults(fn=_photos_list)
    ps = ph.add_parser("set", help="kind, pose or analysis of one photo")
    ps.add_argument("id", type=int)
    ps.add_argument("--kind", choices=["body", "meal"])
    ps.add_argument("--pose", choices=["front", "side", "back", ""])
    ps.add_argument("--analysis", help="the analysis text (\"\" clears it)")
    ps.add_argument("--analysis-file", help="read the analysis from a file, or - for stdin")
    ps.set_defaults(fn=_photos_set)
    exp = sub.add_parser("export", help="everything you logged, in one ZIP (contains health data)")
    exp.add_argument("out")
    exp.set_defaults(fn=_export)
    tlp = sub.add_parser("timelapse", help="a GIF of your training, one body-map frame per day (health data)")
    tlp.add_argument("--out", required=True, help="the GIF file, or - for stdout")
    tlp.add_argument("--from", dest="start", default="", help="first day (YYYY-MM-DD; default your first workout)")
    tlp.add_argument("--to", dest="end", default="", help="last day (YYYY-MM-DD; default today)")
    tlp.set_defaults(fn=_timelapse)
