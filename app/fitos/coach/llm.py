"""Cliente de Claude (real) y su doble (`FakeLLM`). Registra cada llamada en `llm_calls` con costo y caché.

Opus 5.5: el thinking no se desactiva (effort explícito), `tool_choice` forzado da 400, sin prefill; se
activa `fallbacks="default"` (beta `server-side-fallback-2026-07-01`) y siempre se revisa `stop_reason`."""

from __future__ import annotations

import copy
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from datetime import time as dtime
from types import SimpleNamespace
from typing import Any

from sqlalchemy import func, select

from ..core import accounts, prefs, tenancy
from ..core.db import session_scope
from ..core.models import LlmCall
from ..core.settings import get_settings
from ..core.timeutil import local_now, local_tz
from ..i18n import _

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"

# USD por millón de tokens: (input, output, cache_read)
PRICES = {
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
}


def cost_usd(model: str, usage: Any) -> float:
    pin, pout, pcache = PRICES.get(model, PRICES["claude-opus-5-5"])
    inp = getattr(usage, "input_tokens", 0) or 0
    out = getattr(usage, "output_tokens", 0) or 0
    cr = getattr(usage, "cache_read_input_tokens", 0) or 0
    cw = getattr(usage, "cache_creation_input_tokens", 0) or 0
    return (inp * pin + out * pout + cr * pcache + cw * pin * 1.25) / 1e6


def spent_today_usd() -> float:
    start = datetime.combine(local_now().date(), dtime.min, tzinfo=local_tz())
    with session_scope() as db:
        return float(db.scalar(select(func.coalesce(func.sum(LlmCall.cost_usd), 0.0)).where(LlmCall.at >= start)) or 0)


MONTHLY_BUDGET_DEFAULT = 3.0  # USD a calendar month for the whole server, every account together
_MONTH_TTL_S = 60.0  # a chat turn checks it several times: don't reopen every account's database each time
_month_cache: dict[str, float] = {}


def reset_month_cache() -> None:
    _month_cache.clear()


def spent_month_usd() -> float:
    """What every account spent on Claude this calendar month (local time). An account whose database can't
    be read is skipped with a warning: it must never turn the coach off or break a turn."""
    now = time.monotonic()
    cached = dict(_month_cache)  # one read: another thread may clear it at any moment (reset_month_cache)
    if cached and now < cached["until"]:
        return cached["total"]
    today = local_now()
    start = datetime(today.year, today.month, 1, tzinfo=local_tz())
    total = 0.0
    for acc in accounts.all_accounts():
        try:
            with tenancy.as_user(acc.username), session_scope() as db:
                total += float(db.scalar(
                    select(func.coalesce(func.sum(LlmCall.cost_usd), 0.0)).where(LlmCall.at >= start)) or 0)
        except Exception as e:  # noqa: BLE001
            log.warning("monthly Claude spend: skipped account %s (%s)", acc.username, type(e).__name__)
    _month_cache.update(total=total, until=now + _MONTH_TTL_S)
    return total


VAULT = "anthropic"  # server vault: {"api_key", "mode", "model", "monthly_budget"} saved by an admin
WEB_MODES = ("off", "live")


def _saved() -> dict:
    from ..integrations import common  # noqa: PLC0415

    return common.server_vault_read(VAULT) or {}


def monthly_budget() -> float:
    """LLM_MONTHLY_BUDGET_USD in .env wins; else the amount an admin saved on the web; else the default."""
    env = get_settings().llm_monthly_budget_usd
    if env is not None:
        return float(env)
    saved = _saved().get("monthly_budget")
    return float(saved) if saved is not None else MONTHLY_BUDGET_DEFAULT


def api_key() -> str:
    """The Anthropic key: ANTHROPIC_API_KEY in .env wins; else the one an admin saved on the web."""
    return get_settings().anthropic_api_key or _saved().get("api_key") or ""


def config() -> dict:
    """Mode and model saved on the web override the environment; never saved → the environment."""
    s, saved = get_settings(), _saved()
    return {"mode": saved.get("mode") or s.llm_mode, "model": saved.get("model") or s.llm_coach_model,
            "key_source": "env" if s.anthropic_api_key else ("web" if saved.get("api_key") else None)}


def save_config(mode: str | None, model: str | None, key: str | None, monthly_budget: str | None = None) -> None:
    """Admin: store mode / model / key / monthly budget (an empty value keeps what was there). Raises ValueError
    on bad values; a budget must be a number of USD in [0, 1000] ("2,5" works)."""
    from ..integrations import common  # noqa: PLC0415

    mode, model, key = (mode or "").strip(), (model or "").strip(), (key or "").strip()
    raw = (monthly_budget or "").strip().replace(",", ".")
    if mode and mode not in WEB_MODES:
        raise ValueError(mode)
    if model and model not in PRICES:
        raise ValueError(model)
    if len(key) > 300:
        raise ValueError("key")
    budget = None
    if raw:
        try:
            budget = float(raw)
        except ValueError:
            raise ValueError(raw) from None
        if not 0 <= budget <= 1000:  # also refuses nan
            raise ValueError(raw)
    new = dict(_saved())
    new.update({k: v for k, v in (("mode", mode), ("model", model), ("api_key", key)) if v})
    if budget is not None:
        new["monthly_budget"] = budget
    common.server_vault_write(VAULT, new)
    set_llm(None)


def clear_config() -> None:
    from ..integrations import common  # noqa: PLC0415

    common.server_vault_delete(VAULT)
    set_llm(None)


def available() -> bool:
    mode = config()["mode"]
    if mode == "off":
        return False
    if mode == "live" and not api_key():
        return False
    with session_scope() as db:
        budget = float(prefs.get(db, "llm_daily_budget_usd") or 0)
    return spent_today_usd() < budget and spent_month_usd() < monthly_budget()


def _record(purpose: str, model: str, resp: Any, started: float) -> None:
    usage = getattr(resp, "usage", None)
    with session_scope() as db:
        db.add(LlmCall(
            purpose=purpose, model=model,
            input_tokens=getattr(usage, "input_tokens", 0) or 0,
            output_tokens=getattr(usage, "output_tokens", 0) or 0,
            cache_read=getattr(usage, "cache_read_input_tokens", 0) or 0,
            cache_write=getattr(usage, "cache_creation_input_tokens", 0) or 0,
            cost_usd=cost_usd(model, usage) if usage else 0.0,
            latency_ms=int((time.monotonic() - started) * 1000),
            stop_reason=getattr(resp, "stop_reason", None),
        ))
    reset_month_cache()  # the next available() sees this call


class LiveLLM:
    def __init__(self) -> None:
        import anthropic

        self._client = anthropic.AsyncAnthropic(api_key=api_key(), max_retries=2, timeout=90.0)

    async def chat(self, purpose: str, **kw) -> Any:
        """Turno con tools (beta para `fallbacks`). `kw` = model, system, tools, messages, effort, max_tokens."""
        model = kw.pop("model")
        effort = kw.pop("effort", "low")
        started = time.monotonic()
        extra = {"fallbacks": "default"} if model.startswith(("claude-opus", "claude-sonnet")) else {}
        betas = [FALLBACK_BETA] if extra else []
        resp = await self._client.beta.messages.create(
            model=model, output_config={"effort": effort}, betas=betas, cache_control={"type": "ephemeral"},
            **extra, **kw,
        )
        _record(purpose, model, resp, started)
        return resp

    async def parse(self, purpose: str, output_format: type, **kw) -> Any:
        model = kw.pop("model")
        effort = kw.pop("effort", "low")
        started = time.monotonic()
        resp = await self._client.messages.parse(model=model, output_config={"effort": effort},
                                                 output_format=output_format, **kw)
        _record(purpose, model, resp, started)
        return resp


@dataclass
class FakeLLM:
    """Doble para desarrollo y tests. `script` es una cola de respuestas (objetos tipo Message); vacía →
    responde un texto fijo sin tools."""

    script: list[Any] = field(default_factory=list)
    calls: list[dict] = field(default_factory=list)

    async def chat(self, purpose: str, **kw) -> Any:
        self.calls.append(copy.deepcopy({"purpose": purpose, **kw}))
        if self.script:
            resp = self.script.pop(0)
        else:
            last = next((m for m in reversed(kw.get("messages", [])) if m["role"] == "user"), None)
            text = ""
            if last:
                c = last["content"]
                text = c if isinstance(c, str) else next((b.get("text", "") for b in c if b.get("type") == "text"), "")
            resp = fake_message([fake_text(_("(coach simulado) Recibí: {text}", text=text[:120]))])
        _record(purpose, kw.get("model", "fake"), resp, time.monotonic())
        return resp

    async def parse(self, purpose: str, output_format: type, **kw) -> Any:
        self.calls.append({"purpose": purpose, **kw})
        if self.script:
            return self.script.pop(0)
        return SimpleNamespace(stop_reason="end_turn", parsed_output=None, usage=None)


class _Block(SimpleNamespace):
    def model_dump(self, **_kw) -> dict:
        return {k: v for k, v in vars(self).items()}


def fake_text(text: str) -> _Block:
    return _Block(type="text", text=text)


def fake_tool_use(id_: str, name: str, input_: dict) -> _Block:
    return _Block(type="tool_use", id=id_, name=name, input=input_)


def fake_message(content: list, stop_reason: str | None = None) -> SimpleNamespace:
    sr = stop_reason or ("tool_use" if any(b.type == "tool_use" for b in content) else "end_turn")
    usage = SimpleNamespace(input_tokens=0, output_tokens=0, cache_read_input_tokens=0, cache_creation_input_tokens=0)
    return SimpleNamespace(content=content, stop_reason=sr, usage=usage, stop_details=None)


_llm: Any = None


def get_llm() -> Any:
    global _llm
    if _llm is None:
        _llm = FakeLLM() if config()["mode"] == "fake" else LiveLLM()
    return _llm


def set_llm(llm: Any) -> None:
    global _llm
    _llm = llm
