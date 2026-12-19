# Monthly Claude budget for the whole server — short design

## Intent
The server owner wants a hard ceiling on what the coach costs: a fixed amount per calendar month for the
whole server, whoever uses it. Today the only cap is a daily amount per person (`llm_daily_budget_usd`),
which cannot express "3 USD a month in total".

## Goals
- A server-wide monthly budget in USD (default 3.0): the sum of `llm_calls.cost_usd` of **every account**
  in the current calendar month (local time zone).
- `coach.llm.available()` is false once that sum reaches the budget, until the 1st of the next month. The
  daily per-person cap stays as it is; both must pass.
- Set by an admin on the Integrations page, in the existing Claude card next to mode and model (stored in
  the same server vault entry); `LLM_MONTHLY_BUDGET_USD` in `.env` wins when set, like the API key.
- The Claude card shows "this month: US$ x of US$ y (all accounts)".

## Non-goals
- No per-person monthly budgets, no alerts or messages when the budget runs out, no change to how calls are
  recorded or priced.

## Anti-goals
- Running out must never break anything: the existing fallbacks already cover an unavailable coach (rule-based
  evening notes, the morning plan as built by code, a short help reply to free text).
- One person's page shows only the server total, never another account's spending.

## Constraints
- One process; the monthly sum opens each account's database (few accounts), cached briefly so a chat turn
  doesn't reopen them all. Strings through `_()` with English entries. No new dependencies.
- The real guarantee is the spend limit set in the Anthropic Console by the owner; this cap turns the coach
  off before that.

## Approaches
1. **Chosen:** a server-wide monthly budget next to the existing Claude settings, summing every account.
2. A monthly budget per person: the owner pays the total, so per-person amounts don't express the ceiling.
3. Only lowering the daily per-person budget (about 0.10): no code, but it caps every day instead of the
   month and multiplies by the number of accounts. Dropped.

## Decided with the person
- 3 USD a month for the total of all accounts.

## Left to the builder
- The cache duration for the monthly sum, form validation, and where the default lives in settings.
