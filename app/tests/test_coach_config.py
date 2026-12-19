"""An admin turns the coach on and sets its Anthropic key and model from Integrations; .env still wins."""

from __future__ import annotations

import stat

import pytest
from fastapi.testclient import TestClient

from fitos.coach import llm
from fitos.core.settings import get_settings
from fitos.main import app


@pytest.fixture
def env(monkeypatch, tmp_path):
    s = get_settings()
    for k, v in {"data_dir": tmp_path, "secrets_key": "k" * 40, "anthropic_api_key": "", "llm_mode": "off"}.items():
        monkeypatch.setattr(s, k, v)
    llm.set_llm(None)
    yield s
    llm.set_llm(None)


def test_never_saved_means_the_environment(env):
    cfg = llm.config()
    assert cfg["mode"] == "off" and cfg["key_source"] is None and cfg["model"] == env.llm_coach_model
    assert llm.available() is False


def test_saved_mode_key_and_model_turn_it_on(env, tmp_path):
    llm.save_config(mode="live", model="claude-sonnet-5-5", key=" sk-web-key ")
    cfg = llm.config()
    assert cfg == {"mode": "live", "model": "claude-sonnet-5-5", "key_source": "web"}
    assert llm.api_key() == "sk-web-key" and llm.available() is True
    p = tmp_path / "integrations" / "anthropic.json"
    assert stat.S_IMODE(p.stat().st_mode) == 0o600 and "sk-web-key" not in p.read_text()
    llm.save_config(mode="off", model=None, key="")  # an empty key keeps the stored one
    assert llm.api_key() == "sk-web-key" and llm.config()["mode"] == "off"


def test_env_key_wins(env, monkeypatch):
    llm.save_config(mode="live", model=None, key="sk-web")
    monkeypatch.setattr(env, "anthropic_api_key", "sk-env")
    assert llm.api_key() == "sk-env" and llm.config()["key_source"] == "env"


def test_unknown_model_or_mode_is_refused(env):
    with pytest.raises(ValueError):
        llm.save_config(mode="live", model="gpt-9", key="k")
    with pytest.raises(ValueError):
        llm.save_config(mode="sometimes", model=None, key="k")


def test_admin_form_saves_and_never_shows_the_key(env):
    with TestClient(app, follow_redirects=False) as c:
        page = c.get("/integraciones").text
        assert 'action="/integraciones/claude"' in page
        r = c.post("/integraciones/claude", data={"mode": "live", "model": "claude-haiku-5-5", "api_key": "sk-abc123"})
        assert r.status_code == 303 and r.headers["location"] == "/integraciones#claude"
        page = c.get("/integraciones").text
        assert "sk-abc123" not in page and "claude-haiku-5-5" in page
        assert c.post("/integraciones/claude", data={"mode": "", "model": "", "api_key": ""}).status_code == 303
        c.post("/integraciones/claude/quitar")
    assert llm.config()["key_source"] is None


def test_non_admins_get_403(env, monkeypatch):
    from fitos.web import routes_integrations

    monkeypatch.setattr(routes_integrations, "_is_admin", lambda request: False)
    with TestClient(app, follow_redirects=False) as c:
        assert c.post("/integraciones/claude", data={"mode": "live", "model": "", "api_key": "x"}).status_code == 403
        assert c.post("/integraciones/claude/quitar").status_code == 403


def test_admin_form_saves_the_monthly_budget(env):
    with TestClient(app, follow_redirects=False) as c:
        r = c.post("/integraciones/claude", data={"mode": "", "model": "", "api_key": "", "monthly_budget": "2,5"})
        assert r.status_code == 303
        assert llm.monthly_budget() == 2.5
        page = c.get("/integraciones").text
        assert "Este mes (todas las cuentas):" in page and "de 2.50" in page
        c.post("/integraciones/claude", data={"mode": "", "model": "", "api_key": ""})  # empty keeps it
    assert llm.monthly_budget() == 2.5


@pytest.mark.parametrize("bad", ["abc", "-1", "1001", "nan"])
def test_bad_monthly_budget_is_refused(env, bad):
    llm.save_config(mode=None, model=None, key=None, monthly_budget="2")
    with TestClient(app, follow_redirects=False) as c:
        r = c.post("/integraciones/claude", data={"mode": "", "model": "", "api_key": "", "monthly_budget": bad})
        assert r.status_code == 400
    assert llm.monthly_budget() == 2.0
