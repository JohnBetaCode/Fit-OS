# Coach tools for WhatsApp, the web chat and MCP · Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One tool registry that the LLM coach (WhatsApp + Coach tab) and a stdio MCP server both use, with
confirm-before-change in the chats and the coach switchable from the Integrations page.

**Architecture:** `coach/tools.py` keeps schemas + handlers and gains a `kind` per tool and a single `run()`.
Changes from the chats become a pending proposal (`coach/pending.py`) confirmed by yes/no. `fitos/mcp_server.py`
serves the same registry over stdio for `fitos mcp --user <name>`, launched by Claude Code over SSH.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy 2, Anthropic SDK, official `mcp` Python SDK (stdio), pytest.

**Spec:** `docs/superpowers/specs/2026-11-27-coach-tools-mcp-design.md`

## Global Constraints

- Every tool runs inside `tenancy.as_user(name)`; nothing guesses a user. `fitos mcp` requires `--user`.
- Tool kinds: `read` and `log` run immediately everywhere; `change` from `wa`/`web` becomes a proposal.
- Proposal: all change calls of one coach turn, all-or-nothing; lives 30 minutes; answered in its own channel;
  a yes/no up to 2 hours after expiry gets the "expired" reply.
- Yes words: `session_flow.YES` (`si, sí, ok, yes, yep, sure`); no words: `no, nop, cancela, cancelar, cancel`.
- Every user-visible string through `_()` with its English entry (`i18n/en_web.py` or `en_data.py`).
- Tool descriptions for the LLM in Spanish, like the existing ones; `strict` schemas as today.
- Every change writes an `AuditLog` row (`actor="llm"` from chats, `actor="mcp"` from MCP).
- API key: server vault name `anthropic`; `.env` `ANTHROPIC_API_KEY` wins. Mode/model saved on the web override
  the environment; never saved → environment. Budget stays the per-person pref `llm_daily_budget_usd`.
- Big reads capped: `get_wearable_days` ≤ 400 days, `get_activities` ≤ 300 rows; `run()` output truncated at
  20 000 characters (as `agent._run_tool` does today).
- `make test` and `make lint` green after every task; commits straight to `main`; no deploy without consent.

## Review Focus

1. "sí" in WhatsApp with **no** proposal must behave exactly as today (starts the plan before a session,
   reaches the coach during one). Test in Task 5.
2. A two-call proposal where the second call fails at confirm time must leave **nothing** changed. Test in Task 5.
3. The validation dry run of a change tool must not persist anything (e.g. `move_plan` dry run leaves both days
   as they were). Test in Task 5.
4. `fitos mcp` with `FITOS_USER` set or a single account and no `--user` must exit with an error. Test in Task 8.
5. A WHOOP-less person calling the wearable/activity/rest tools gets an empty result, not a crash. Test in Task 2.

---

### Task 1: Registry with kinds and one entry point

**Files:**
- Modify: `app/fitos/coach/tools.py` (add `KINDS`, `run`, `specs`)
- Modify: `app/fitos/coach/agent.py:93-106` (`_run_tool` delegates to `tools.run`)
- Test: `app/tests/test_coach_tools.py` (new)

**Interfaces:**
- Produces: `KINDS: dict[str, Literal["read", "log", "change"]]`; `run(db: Session, name: str, args: dict, *, actor:
  str = "llm") -> Any` (raises `ToolError`; unknown name → `ToolError`); `specs(kinds: set[str] | None = None) ->
  list[dict]` (the `TOOLS` entries, filtered).

- [ ] **Step 1: Write the failing tests**

```python
def test_every_tool_has_a_kind_and_a_handler():
    names = {t["name"] for t in tools.TOOLS}
    assert names == set(tools.HANDLERS) == set(tools.KINDS)
    assert tools.KINDS["swap_exercise"] == "change" and tools.KINDS["log_set"] == "log"
    assert tools.KINDS["get_profile"] == "read"

def test_run_unknown_tool_raises(db):
    with pytest.raises(tools.ToolError):
        tools.run(db, "nope", {})
```

- [ ] **Step 2: Run** `cd app && . .venv/bin/activate && pytest tests/test_coach_tools.py -q` → FAIL (`KINDS`).
- [ ] **Step 3: Implement** `KINDS`, `run`, `specs`; `agent._run_tool` calls `tools.run` inside its
  `session_scope()` and keeps its JSON/20 000-char shaping and error mapping. `actor` is passed to handlers that
  write (`swap_exercise`, `log_set`, `delete_last_set` use it instead of the literal `"llm"`).
- [ ] **Step 4: Run** `make test` → all pass.
- [ ] **Step 5: Commit** `refactor(coach): tool kinds and a single run() for every caller`

### Task 2: New read tools

**Files:**
- Modify: `app/fitos/coach/tools.py`
- Test: `app/tests/test_coach_tools.py`

**Interfaces:**
- Consumes: `coach.context.build(db, days, on)`, `body.rest.build(db, today, rango)`,
  `body.composition.points/summary`, `body.activities.listing/totals`, `readiness.source`, `readiness.rows_between`.
- Produces (all `read`): `get_context {days: int|null, date: str|null}`; `get_plans {from: str, to: str}`
  (each plan: id, date, status, focus, items with id/exercise/sets/reps/kg/rir/note); `get_wearable_days {from,
  to, kinds: [str]|null}` → `{source, days: {iso: {kind: value}}}`; `get_activities {from, to, sport|null}` →
  `{totals: [...], items: [...]}`; `get_rest_summary {rango: "7d"|"30d"|"90d"|"1a"|"todo"}` → `rest.build` minus
  `charts`; `get_composition {days: int|null}` → `summary` + last 10 points.

- [ ] **Step 1: Write the failing tests** (demo-free, synthetic rows like `tests/test_rest.py`):

```python
def test_reads_without_a_wearable_are_empty(db):
    assert tools.run(db, "get_wearable_days", {"from": "2026-11-01", "to": "2026-11-26", "kinds": None}) == {
        "source": None, "days": {}}
    assert tools.run(db, "get_activities", {"from": "2026-11-01", "to": "2026-11-26", "sport": None})["items"] == []
    assert tools.run(db, "get_rest_summary", {"rango": "30d"}) == {"active": False}

def test_wearable_days_range_is_capped(db, vault):  # vault/_activate helpers as in test_rest.py
    with pytest.raises(tools.ToolError):
        tools.run(db, "get_wearable_days", {"from": "2024-01-01", "to": "2026-11-26", "kinds": None})

def test_get_plans_lists_items(db):  # put_custom_plan two days, then read them back
    ...assert [p["date"] for p in out] == ["2026-11-27", "2026-11-28"] and out[0]["items"][0]["sets"] == 4
```

- [ ] **Step 2: Run** `pytest tests/test_coach_tools.py -q` → FAIL.
- [ ] **Step 3: Implement** the six handlers + schemas (Spanish descriptions). Dates parse with
  `date.fromisoformat`; bad dates or `to < from` → `ToolError`. `get_wearable_days` uses
  `readiness.source(db)`; no source → `{"source": None, "days": {}}`.
- [ ] **Step 4: Run** `make test` → pass.
- [ ] **Step 5: Commit** `feat(coach): read tools for context, plans, wearable days, activities, rest and composition`

### Task 3: `move_plan` and `rest_day` services

**Files:**
- Modify: `app/fitos/training/service.py` (two functions)
- Modify: `app/fitos/body/days.py:15` (`KINDS` gains `"rest"`; label "Descanso"/"Rest")
- Test: `app/tests/test_plan_moves.py` (new)

**Interfaces:**
- Produces: `move_plan(db, src: date, dst: date, *, actor: str = "user") -> PlannedSession` (the new plan);
  `rest_day(db, on: date, *, actor: str = "user") -> str` returning `"skipped"` or `"marked"`.

- [ ] **Step 1: Write the failing tests**

```python
def test_move_copies_the_plan_and_rests_the_source(db, catalog):
    src = put_custom_plan(db, D, "Espalda", ITEMS); src.program_day_id = day.id
    new = move_plan(db, D, D + timedelta(days=1))
    assert new.date == D + timedelta(days=1) and new.program_day_id == day.id
    assert [i.exercise_id for i in new.items] == [i.exercise_id for i in src.items] and src.status == "skipped"

def test_move_replaces_a_proposed_target_and_refuses_bad_cases(db, catalog):
    # target proposed → replaced; target completed → ValueError; dst in the past → ValueError;
    # source with a live session → ValueError

def test_rest_day_skips_a_plan_or_marks_an_empty_day(db, catalog):
    assert rest_day(db, D) == "skipped"           # plan exists, not started
    assert rest_day(db, D + timedelta(days=2)) == "marked"
    assert days.between(db, D + timedelta(days=2), D + timedelta(days=2))[D + timedelta(days=2)].kind == "rest"

async def test_morning_message_skips_a_rest_day(...):  # reuse the morning-plan test setup in test_wa_flow
    assert await send_morning_plan() == "día marcado: Descanso"  # in the test's language
```

- [ ] **Step 2: Run** `pytest tests/test_plan_moves.py -q` → FAIL.
- [ ] **Step 3: Implement.** `move_plan` copies items via `put_custom_plan`-like construction (keep
  `target_note`, weights, `slot` incl. `duration_min`), sets `program_day_id`, `rationale`, `equipment_profile_id`,
  marks the source `skipped`, writes an `AuditLog` (`tool="move_plan"`). Messages via `_()`.
- [ ] **Step 4: Run** `make test` → pass.
- [ ] **Step 5: Commit** `feat(training): move a day's plan and mark rest days`

### Task 4: New log and change tools

**Files:**
- Modify: `app/fitos/coach/tools.py`
- Test: `app/tests/test_coach_tools.py`

**Interfaces:**
- Consumes: Task 3 services; `assist.add/remove/move/finish_item/log_cardio/focus_on`; `tr.put_custom_plan`.
- Produces: `log_cardio {minutes: number, exercise_id: str|null, details: {level, speed_kmh, incline_pct, steps,
  distance_km} (all nullable)}` (log); `log_set` gains `exercise_id: str|null` (any item of today's live plan);
  change tools `put_day_plan {date, focus, items: [{exercise, sets, reps:[lo,hi]|null, rir|null, weight_kg|null,
  minutes:[lo,hi]|null, note|null}], rationale|null}`, `move_plan {from, to}`, `rest_day {date}`,
  `add_exercise {exercise_id}`, `remove_exercise {planned_item_id}`, `move_exercise {planned_item_id, direction:
  "up"|"down"}`, `finish_exercise {planned_item_id}`. Each change handler returns `{"ok": True, "summary": str}`.
  Also `summarize(db, name, args) -> str`: the one-line human summary used in proposals (Spanish source, `_()`).

- [ ] **Step 1: Write the failing tests**: `log_set` with `exercise_id` of a non-current item logs there;
  `log_cardio` logs `duration_s=1200` for `minutes=20`; each change tool runs against a synthetic plan and
  returns its summary; `summarize(db, "move_plan", {"from": "2026-11-26", "to": "2026-11-27"})` mentions both dates.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** the handlers (`ValueError`/`LookupError` from services → `ToolError`).
- [ ] **Step 4: Run** `make test` → pass.
- [ ] **Step 5: Commit** `feat(coach): plan, rest-day and live-session change tools; cardio and any-item logging`

### Task 5: Proposals and confirmation in the chats

**Files:**
- Create: `app/fitos/coach/pending.py`
- Modify: `app/fitos/coach/agent.py` (change tools from `wa`/`web` → proposal), `app/fitos/wa/session_flow.py:288`
  (`handle_text` checks proposals first), `app/fitos/web/routes_main.py` (two POST routes),
  `app/fitos/web/templates/coach.html` (Confirm/Cancel under the last assistant message when a proposal exists),
  `app/fitos/core/prefs.py` (default `coach_pending: None`)
- Test: `app/tests/test_coach_pending.py` (new)

**Interfaces:**
- Produces: `pending.add(db, channel: str, thread_id: int | None, name: str, args: dict, summary: str) -> None`
  (same turn = same `turn_id` appends; a new turn replaces); `pending.get(db, channel) -> dict | None` (fresh only);
  `pending.expired_recently(db, channel) -> bool` (expired < 2 h ago); `pending.confirm(db, channel) -> list[str]`
  (runs all calls in one savepoint via `tools.run(actor="llm")`, returns summaries; on `ToolError` rolls back
  and raises it); `pending.cancel(db, channel) -> bool`. Pref value: `{"turn_id", "channel", "thread_id",
  "created_at", "calls": [{"name", "args", "summary"}]}`.
- `agent.coach_reply` creates a `turn_id` per call; for a `change` tool it runs `tools.run` inside a nested
  transaction that is always rolled back (the dry run), then `pending.add`, and returns to the model
  `"PENDIENTE de confirmación: <summary>. Pregunta al usuario."`.
- Web: `POST /coach/confirmar` and `POST /coach/cancelar` (form `thread_id: str = Form("")`), redirect to
  `/coach?t=<id>`.

- [ ] **Step 1: Write the failing tests**

```python
async def test_change_from_whatsapp_waits_for_yes(db, fake_llm_calling("move_plan", {...})):
    await coach_reply("pasa el plan de hoy a mañana", channel="wa")
    assert plan_for(db, TODAY).status == "proposed"        # dry run left nothing
    assert pending.get(db, "wa")["calls"][0]["name"] == "move_plan"
    assert await handle_text(0, "sí") == "coach_confirm" and plan_for(db, TODAY).status == "skipped"

async def test_two_calls_confirm_together_and_roll_back_together(...):
    # rest_day(today) + put_day_plan(tomorrow with a bad exercise id at confirm time) → nothing changed, reply names it

async def test_no_drops_the_proposal_and_late_yes_says_expired(...):
    # "no" → pending.get is None; created_at 40 min ago → "sí" replies the expired text, plan untouched

async def test_si_without_a_proposal_works_as_today(...):
    # before a session: "sí" starts today's plan; during one: reaches the coach (FakeLLM records the text)

def test_web_confirm_and_cancel_routes(client, ...):  # POST /coach/confirmar applies; /coach/cancelar drops
```

- [ ] **Step 2: Run** `pytest tests/test_coach_pending.py -q` → FAIL.
- [ ] **Step 3: Implement** `pending.py`, the agent change path, the WhatsApp check at the top of `handle_text`
  (yes/no words only, own channel `"wa"`), the routes and the buttons. Replies via `_()`:
  "Hecho ✅: {summary}" per call, "Listo, no cambio nada.", "Esa propuesta expiró: pídemela otra vez.",
  "No pude aplicarlo ({error}); no cambié nada."
- [ ] **Step 4: Run** `make test` → pass (incl. `test_i18n.py`, `test_forms.py`).
- [ ] **Step 5: Commit** `feat(coach): changes from WhatsApp and the web chat wait for a yes`

### Task 6: Prompt update

**Files:**
- Modify: `app/fitos/coach/prompts.py` (both languages)
- Test: `app/tests/test_coach_tools.py`

- [ ] **Step 1: Test** `test_prompts_explain_confirmation`: both `SYSTEM_PROMPTS["es"]` and `["en"]` mention the
  pending confirmation and the plan rules (contain `"PENDIENTE"`/`"PENDING"` and "progresión doble"/"double
  progression").
- [ ] **Step 2: Run** → FAIL. **Step 3:** add: tool kinds; "never say a change is done while it is pending";
  plan-day rules (double progression, RIR 1–2 compounds / 0–1 isolation, every item's note cites the evidence,
  3–4 hard sets per exercise, fit `session_minutes`). **Step 4:** `make test` → pass.
- [ ] **Step 5: Commit** `feat(coach): prompt for confirmations and day planning`

### Task 7: Coach switch, key and model from Integrations

**Files:**
- Modify: `app/fitos/coach/llm.py` (`config()`, `available()`, `get_llm()`, `LiveLLM`)
- Modify: `app/fitos/web/routes_integrations.py` (admin POST `/integraciones/claude` and `/integraciones/claude/quitar`)
- Modify: `app/fitos/web/templates/integrations.html` (Claude card form, admin only)
- Modify: `app/fitos/coach/agent.py` (model from `llm.config()`)
- Test: `app/tests/test_coach_config.py` (new)

**Interfaces:**
- Produces: `llm.config() -> dict` with `mode: "off"|"live"|"fake"`, `model: str`, `key_source: "env"|"web"|None`;
  `llm.save_config(mode: str | None, model: str | None, key: str | None) -> None` (server vault `anthropic`:
  `{"api_key", "mode", "model"}`; empty key keeps the stored one); `llm.clear_config()`; saving resets the cached
  client (`set_llm(None)`).

- [ ] **Step 1: Write the failing tests**: env key wins over a web key; never-saved → env mode; saved
  `mode="live"` with a web key → `available()` true under budget; non-admin POST → 403, read-only view → 403;
  the key never appears in the page HTML; empty form fields don't 422.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement** (models offered: the keys of `llm.PRICES`).
- [ ] **Step 4: Run** `make test` → pass.
- [ ] **Step 5: Commit** `feat(coach): admins turn the coach on and set its key and model from Integrations`

### Task 8: MCP server over stdio

**Files:**
- Modify: `app/requirements.txt` (add `mcp>=1.9,<2`)
- Create: `app/fitos/mcp_server.py`
- Modify: `app/fitos/cli.py` (subcommand `mcp`, scope `"user"`, explicit `--user` required)
- Modify: `Makefile` (target `mcp-config`: prints the `claude mcp add` command built from `deploy/target.env`)
- Modify: `docs/development.md` (section "MCP"), `CLAUDE.md` (one line in Commands)
- Test: `app/tests/test_mcp.py` (new)

**Interfaces:**
- Consumes: `tools.specs()`, `tools.run(actor="mcp")`, `tools.KINDS`.
- Produces: `build_server(user: str) -> mcp.server.lowlevel.Server` (list_tools from `specs()` with
  annotations `readOnlyHint` for `read`, `destructiveHint` for `change`; call_tool opens `tenancy.as_user(user)` +
  `session_scope()`, returns the JSON text; `ToolError` → `isError` result); `serve(user: str) -> None` (stdio).

- [ ] **Step 1: Write the failing tests** with the SDK's in-memory pair
  (`mcp.shared.memory.create_connected_server_and_client_session`):

```python
async def test_lists_and_calls_tools(...):
    tools_ = (await client.list_tools()).tools
    assert {"get_today", "move_plan"} <= {t.name for t in tools_}
    assert next(t for t in tools_ if t.name == "get_today").annotations.readOnlyHint is True
    res = await client.call_tool("rest_day", {"date": "2026-11-30"})
    assert not res.isError and days.between(...)[...].kind == "rest"

def test_mcp_requires_an_explicit_user(monkeypatch):
    monkeypatch.setenv("FITOS_USER", "tester")
    with pytest.raises(SystemExit):
        cli.main(["mcp"])
```

- [ ] **Step 2: Run** `pip install -r requirements.txt` in the venv, then `pytest tests/test_mcp.py -q` → FAIL.
- [ ] **Step 3: Implement** `mcp_server.py`, the CLI command (errors before touching any data if `--user` is
  missing), the Makefile target and the docs (example: `claude mcp add fitos -- ssh <host> "cd <repo> &&
  docker compose exec -T fitos fitos mcp --user <name>"`; real host only in `deploy/target.env`).
- [ ] **Step 4: Run** `make test && make lint` → pass; `make dev` image builds with the new requirement.
- [ ] **Step 5: Commit** `feat(mcp): fitos mcp serves the coach tools over stdio`

### Task 9: Ship (needs the owner's yes)

- [ ] Ask for consent; `git push`, `make deploy`, verify health and logs.
- [ ] `make mcp-config` and register the server in Claude Code (`claude mcp add …`); list tools; call
  `get_today` and `get_rest_summary` to verify.
- [ ] Owner enters the Anthropic key and turns the coach on in Integrations (never in chat); test one read and one
  confirmed change from WhatsApp.
