"""`fitos mcp --user <name>` serves the coach tools over MCP (stdio), as that person, to Claude Code."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from test_days import world  # noqa: F401 (fixture)

from fitos import cli
from fitos.body import days
from fitos.core.db import session_scope
from fitos.core.models import AuditLog
from fitos.core.timeutil import local_today
from fitos.mcp_server import build_server


async def test_lists_and_calls_tools(world):  # noqa: F811
    async with create_connected_server_and_client_session(build_server("tester")) as client:
        listed = (await client.list_tools()).tools
        names = {t.name for t in listed}
        assert {"get_today", "get_context", "move_plan", "log_set"} <= names
        by = {t.name: t for t in listed}
        assert by["get_today"].annotations.readOnlyHint is True
        assert by["move_plan"].annotations.destructiveHint is True
        d = local_today() + timedelta(days=5)
        res = await client.call_tool("rest_day", {"date": d.isoformat()})
        assert not res.isError and json.loads(res.content[0].text)["ok"] is True
        bad = await client.call_tool("move_plan", {"from": d.isoformat(), "to": "2000-01-01"})
        assert bad.isError
    with session_scope() as db:
        assert days.between(db, d, d)[d].kind == "rest"
        assert db.query(AuditLog).filter(AuditLog.tool == "mark_day").count() >= 1


def test_mcp_requires_an_explicit_user(monkeypatch):
    monkeypatch.setenv("FITOS_USER", "tester")
    with pytest.raises(SystemExit) as e:
        cli.main(["mcp"])
    assert "--user" in str(e.value)


def test_user_can_follow_the_subcommand():
    with pytest.raises(SystemExit) as e:
        cli.main(["mcp", "--user", "nobody"])  # parsed (not "unrecognized arguments"), then: no such account
    assert "nobody" in str(e.value)


def test_tool_command_runs_read_tools_only(world, capsys):  # noqa: F811
    from fitos.cli_domain import _tool

    class Args:
        name = "get_profile"
        args = ""

    capsys.readouterr()
    assert _tool(Args()) == 0
    out = json.loads(capsys.readouterr().out)
    assert "goal" in out or "profile" in out
    Args.name, Args.args = "rest_day", '{"date": "2030-01-01"}'
    assert _tool(Args()) == 2  # changes go through the chats or MCP, not this reader
    Args.name, Args.args = "nope", ""
    assert _tool(Args()) == 2
    Args.name, Args.args = "get_plans", "{bad json"
    assert _tool(Args()) == 2
