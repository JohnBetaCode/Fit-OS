"""The coach turns off once the whole server has spent its monthly Claude budget (every account counts)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import bcrypt
import pytest

from fitos.coach import llm
from fitos.core import accounts, prefs, tenancy
from fitos.core import db as dbmod
from fitos.core.db import session_scope
from fitos.core.models import Base, LlmCall
from fitos.core.settings import get_settings
from fitos.integrations import common

PANAMA = ZoneInfo("America/Panama")


@pytest.fixture
def env(monkeypatch, tmp_path):
    s = get_settings()
    for k, v in {"data_dir": tmp_path, "secrets_key": "k" * 40, "anthropic_api_key": "", "llm_mode": "off"}.items():
        monkeypatch.setattr(s, k, v)
    llm.set_llm(None)
    llm.reset_month_cache()
    with session_scope() as db:  # only the monthly gate is under test: the daily one stays out of the way
        prefs.set_(db, "llm_daily_budget_usd", 100.0)
    yield s
    llm.set_llm(None)
    llm.reset_month_cache()


@pytest.fixture
def alex():
    accounts.create("alex", "Alex", password_hash=bcrypt.hashpw(b"clave", bcrypt.gensalt(rounds=4)).decode())
    eng = dbmod.init_engine("sqlite:///:memory:", user="alex")
    Base.metadata.create_all(eng)
    yield "alex"
    dbmod.dispose("alex")


def _freeze(monkeypatch, local: datetime) -> None:
    monkeypatch.setattr("fitos.coach.llm.local_now", lambda: local)


def _spend(user: str, cost: float, at: datetime) -> None:
    with tenancy.as_user(user), session_scope() as db:
        db.add(LlmCall(purpose="t", model="m", cost_usd=cost, at=at))
    llm.reset_month_cache()


def test_month_sums_every_account(env, alex, monkeypatch):
    _freeze(monkeypatch, datetime(2026, 12, 15, 12, 0, tzinfo=UTC))
    _spend("tester", 1.0, datetime(2026, 12, 10, 9, 0, tzinfo=UTC))
    _spend("alex", 1.5, datetime(2026, 12, 5, 9, 0, tzinfo=UTC))
    _spend("alex", 5.0, datetime(2026, 11, 20, 9, 0, tzinfo=UTC))  # last month
    assert llm.spent_month_usd() == pytest.approx(2.5)


def test_month_edges_follow_local_time(env, monkeypatch):
    monkeypatch.setattr(env, "tz", "America/Panama")
    _freeze(monkeypatch, datetime(2026, 12, 15, 12, 0, tzinfo=PANAMA))
    _spend("tester", 0.7, datetime(2026, 12, 1, 5, 30, tzinfo=UTC))  # 00:30 local on Dec 1 → December
    _spend("tester", 0.4, datetime(2026, 12, 1, 4, 30, tzinfo=UTC))  # 23:30 local on Nov 30 → November
    assert llm.spent_month_usd() == pytest.approx(0.7)


def test_unreadable_account_is_skipped(env, monkeypatch):
    _freeze(monkeypatch, datetime(2026, 12, 15, 12, 0, tzinfo=UTC))
    _spend("tester", 0.8, datetime(2026, 12, 2, 9, 0, tzinfo=UTC))
    accounts.create("ghost", "Ghost", password_hash="x")  # no database at all
    assert llm.spent_month_usd() == pytest.approx(0.8)


def test_coach_turns_off_at_the_monthly_budget(env, monkeypatch):
    _freeze(monkeypatch, datetime(2026, 12, 15, 12, 0, tzinfo=UTC))
    llm.save_config("live", None, "sk-test")
    _spend("tester", 2.9, datetime(2026, 12, 3, 9, 0, tzinfo=UTC))
    assert llm.available() is True
    _spend("tester", 0.1, datetime(2026, 12, 4, 9, 0, tzinfo=UTC))
    assert llm.available() is False


def test_zero_budget_turns_it_off(env, monkeypatch):
    monkeypatch.setattr(env, "llm_monthly_budget_usd", 0.0)
    llm.save_config("live", None, "sk-test")
    assert llm.available() is False


def test_budget_source_order(env, monkeypatch):
    assert llm.monthly_budget() == 3.0
    common.server_vault_write(llm.VAULT, {"monthly_budget": 5.0})
    assert llm.monthly_budget() == 5.0
    monkeypatch.setattr(env, "llm_monthly_budget_usd", 1.0)
    assert llm.monthly_budget() == 1.0


async def test_a_recorded_call_is_seen_at_once(env):
    llm.save_config("live", None, "sk-test")
    _spend("tester", 2.99, datetime.now(UTC))
    assert llm.available() is True  # 2.99 is now cached
    usage = SimpleNamespace(input_tokens=0, output_tokens=1000, cache_read_input_tokens=0,
                            cache_creation_input_tokens=0)  # 1000 Opus output tokens = 0.02 USD
    fake = llm.FakeLLM(script=[SimpleNamespace(content=[llm.fake_text("ok")], stop_reason="end_turn",
                                               usage=usage, stop_details=None)])
    await fake.chat("t", model="claude-opus-5-5", messages=[])
    assert llm.available() is False


def test_an_empty_env_value_means_unset(monkeypatch):
    from fitos.core.settings import Settings  # noqa: PLC0415

    monkeypatch.setenv("LLM_MONTHLY_BUDGET_USD", "")  # what .env.example ships
    assert Settings().llm_monthly_budget_usd is None


def test_coach_page_names_the_monthly_cap(env):
    from fastapi.testclient import TestClient  # noqa: PLC0415

    from fitos.main import app  # noqa: PLC0415

    with TestClient(app) as c:  # coach off: the reason must include the server's monthly cap
        assert "tope mensual del servidor" in c.get("/coach").text
