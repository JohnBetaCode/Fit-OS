"""The coach's tool registry: one set of tools for the WhatsApp coach, the web chat and MCP."""

from __future__ import annotations

import pytest

from fitos.coach import tools


def test_every_tool_has_a_kind_and_a_handler():
    names = {t["name"] for t in tools.TOOLS}
    assert names == set(tools.HANDLERS) == set(tools.KINDS)
    assert tools.KINDS["swap_exercise"] == "change" and tools.KINDS["log_set"] == "log"
    assert tools.KINDS["get_profile"] == "read"
    assert set(tools.KINDS.values()) <= {"read", "log", "change"}


def test_specs_filter_by_kind():
    reads = {t["name"] for t in tools.specs({"read"})}
    assert "get_profile" in reads and "swap_exercise" not in reads
    assert len(tools.specs()) == len(tools.TOOLS)


def test_run_unknown_tool_raises(db):
    with pytest.raises(tools.ToolError):
        tools.run(db, "nope", {})


def test_run_calls_the_handler(db):
    out = tools.run(db, "get_profile", {})
    assert "profile" in out or "sex" in str(out)
