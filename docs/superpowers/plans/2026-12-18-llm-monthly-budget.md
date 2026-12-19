# Monthly Claude Budget Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the coach off once the whole server has spent a monthly amount (default 3 USD) on Claude.

**Architecture:** `coach/llm.py` gains a server-wide monthly sum of `llm_calls.cost_usd` (looping over every
account's database), a `monthly_budget()` read from `.env` → server vault → default, and one more condition in
`available()`. The admin sets the amount in the existing Claude card on Integrations.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy 2, Jinja, pytest.

**Spec:** `docs/superpowers/specs/2026-12-18-llm-monthly-budget-design.md`

## Global Constraints
- Default 3.0 USD; `LLM_MONTHLY_BUDGET_USD` in `.env` wins; else the value an admin saved (server vault entry
  `anthropic`, key `monthly_budget`).
- The month is the calendar month in the local time zone (`core.timeutil.local_tz()`).
- The daily per-person cap (`llm_daily_budget_usd`) stays; both must pass.
- Every user-visible string through `_()` with its English entry in `fitos/i18n/en_web.py`.
- No new dependencies. Ruff at 110. Comments and commits in English.

## Review Focus
1. An account in `accounts.sqlite` whose database can't be read (missing tables, provisioning failed) → it is
   skipped with a warning; the coach keeps answering.
2. Month edges in local time: a call at 00:30 local on the 1st belongs to the new month; one at 23:30 local
   on the last day belongs to the old month (both are the next UTC day).
3. A budget of 0 → coach off.
4. A form value that is text, negative or above 1000 → 400, the previous value is kept.
5. A call just recorded is seen by the next `available()` (the short cache is cleared on every record).

---

### Task 1: Server-wide monthly spend and the budget gate

**Files:**
- Modify: `app/fitos/core/settings.py` (next to `llm_fast_model`)
- Modify: `app/fitos/coach/llm.py` (`available()`, `_record()`, new functions)
- Modify: `.env.example` (LLM block)
- Test: `app/tests/test_coach_budget.py` (new)

**Interfaces:**
- Produces: `llm.MONTHLY_BUDGET_DEFAULT = 3.0`; `llm.monthly_budget() -> float`;
  `llm.spent_month_usd() -> float` (all accounts, cached ~60 s); `llm.reset_month_cache() -> None`;
  `Settings.llm_monthly_budget_usd: float | None = None`.

- [ ] **Step 1: Write the failing tests** in `app/tests/test_coach_budget.py`. Reuse the `env` fixture shape
  of `test_coach_config.py` (tmp `data_dir`, `secrets_key`, empty key, mode off) and the `alex` fixture shape
  of `test_multiuser.py` (second account, in-memory database). Insert `LlmCall(purpose="t", model="m",
  cost_usd=…, at=…)` rows per account with `tenancy.as_user(...)` + `session_scope()`; call
  `llm.reset_month_cache()` after inserting.

```python
def test_month_sums_every_account(env, alex):
    # tester 1.0 this month, alex 1.5 this month, alex 5.0 last month
    assert llm.spent_month_usd() == pytest.approx(2.5)

def test_month_edges_follow_local_time(env):
    # local tz America/Panama (-05): 2026-12-01 00:30 local = 05:30 UTC → December;
    # 2026-11-30 23:30 local = 2026-12-01 04:30 UTC → November. Freeze "now" in December.
    assert llm.spent_month_usd() == pytest.approx(<only the 00:30 row>)

def test_unreadable_account_is_skipped(env):
    accounts.create("ghost", "Ghost", password_hash="x")  # no tables in its database
    assert llm.spent_month_usd() == pytest.approx(<tester's rows>)

def test_coach_turns_off_at_the_monthly_budget(env):
    llm.save_config("live", None, "sk-test")             # daily pref left at its default
    # 2.9 spent → available; 3.0 spent → not available
    ...

def test_zero_budget_turns_it_off(env, monkeypatch):
    monkeypatch.setattr(env, "llm_monthly_budget_usd", 0.0)
    llm.save_config("live", None, "sk-test")
    assert llm.available() is False

def test_budget_source_order(env, monkeypatch):
    assert llm.monthly_budget() == 3.0
    common.server_vault_write(llm.VAULT, {"monthly_budget": 5.0})   # integrations.common; the form is Task 2
    assert llm.monthly_budget() == 5.0
    monkeypatch.setattr(env, "llm_monthly_budget_usd", 1.0)
    assert llm.monthly_budget() == 1.0

async def test_a_recorded_call_is_seen_at_once(env):
    # spent 2.99 (cached), then a FakeLLM call whose recorded cost crosses 3.0 → available() is False
```

  Freeze "now" by monkeypatching `fitos.coach.llm.local_now` (it is imported there).

- [ ] **Step 2: Run and watch them fail**

Run: `cd app && . .venv/bin/activate && pytest -q tests/test_coach_budget.py`
Expected: FAIL with `AttributeError: module 'fitos.coach.llm' has no attribute 'spent_month_usd'`.

- [ ] **Step 3: Implement** in `llm.py`:
  - `spent_month_usd()`: month start = first day of `local_now()`'s month at 00:00 in `local_tz()`; for each
    `accounts.all_accounts()` sum `LlmCall.cost_usd` with `at >= start` inside `tenancy.as_user(username)` +
    `session_scope()`; wrap each account in `try/except Exception` → `log.warning` and skip. Cache the total
    in a module dict with a 60 s expiry; `reset_month_cache()` clears it; `_record()` calls it.
  - `monthly_budget()`: `get_settings().llm_monthly_budget_usd` if not None, else `float(_saved()["monthly_budget"])`
    if present, else `MONTHLY_BUDGET_DEFAULT`.
  - `available()`: after the daily check, also `spent_month_usd() < monthly_budget()`.
  - `settings.py`: `llm_monthly_budget_usd: float | None = None`.
  - `.env.example`: `LLM_MONTHLY_BUDGET_USD=` with a comment line above it (no trailing comments).

- [ ] **Step 4: Run them green**, then the coach files.

Run: `pytest -q tests/test_coach_budget.py tests/test_coach_config.py tests/test_coach_and_pages.py`
Expected: all pass.

- [ ] **Step 5: Commit** `feat(coach): a monthly budget for the whole server`.

### Task 2: The admin sets it and everyone sees the month's total

**Files:**
- Modify: `app/fitos/coach/llm.py` (`save_config`)
- Modify: `app/fitos/web/routes_integrations.py` (`integrations_page`, `claude_save`)
- Modify: `app/fitos/web/templates/integrations.html` (Claude card)
- Modify: `app/fitos/i18n/en_web.py`
- Test: `app/tests/test_coach_config.py`

**Interfaces:**
- Consumes: `llm.spent_month_usd()`, `llm.monthly_budget()` (Task 1).
- Produces: `llm.save_config(mode, model, key, monthly_budget: str | None = None) -> None` — empty keeps the
  saved value; a value that isn't a number in [0, 1000] raises `ValueError`.

- [ ] **Step 1: Write the failing tests** in `test_coach_config.py`, in the style of
  `test_admin_form_saves_and_never_shows_the_key`:

```python
def test_admin_form_saves_the_monthly_budget(env):
    # POST /integraciones/claude with monthly_budget="2.5" → 303; llm.monthly_budget() == 2.5
    # GET /integraciones shows "US$ 0.000" and "2.50" in the Claude card ("this month … all accounts" line)

@pytest.mark.parametrize("bad", ["abc", "-1", "1001"])
def test_bad_monthly_budget_is_refused(env, bad):
    # 400, and llm.monthly_budget() is unchanged
```

- [ ] **Step 2: Run and watch them fail** — `pytest -q tests/test_coach_config.py` → the new tests FAIL
  (unexpected keyword / no such text on the page).

- [ ] **Step 3: Implement**: `save_config` parses and stores `monthly_budget` (as a float) with the others;
  `claude_save` takes `monthly_budget: str = Form("")` (a string, per the empty-field rule in CLAUDE.md);
  `integrations_page` passes `llm_month=llm.spent_month_usd()` and `month_budget=llm.monthly_budget()`;
  the card gets a line `_("Este mes (todas las cuentas):") US$ x _("de {budget}")` for everyone, and the admin
  form a fourth field `_("Tope al mes (US$)")` with the current value as placeholder (the grid goes to 5
  columns). Change the note under the form to say the monthly cap is for the whole server and the daily one
  per person is in Settings. English entries for every new string.

- [ ] **Step 4: Run the whole suite and lint**

Run: `make test` and `make lint`
Expected: all pass, `All checks passed!` (`test_i18n.py` covers the new strings).

- [ ] **Step 5: Commit** `feat(web): set the monthly Claude budget on Integrations`.
