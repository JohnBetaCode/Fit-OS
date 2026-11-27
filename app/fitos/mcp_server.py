"""MCP server over stdio: the coach's tools (coach/tools.py) for an MCP client such as Claude Code.

Started per person, `fitos mcp --user <name>`, usually over SSH:
`ssh <host> "cd <repo> && docker compose exec -T fitos fitos mcp --user <name>"`. Every call runs as that person in
its own transaction. Changes run at once here: the client's own permission prompt is the confirmation (in the
WhatsApp and web chats they wait for a yes instead, coach/pending.py). Writes are audited with actor "mcp".
"""

from __future__ import annotations

import json
from typing import Any

import anyio
import mcp.types as types
from mcp.server.lowlevel import Server

from .coach import tools
from .core import tenancy
from .core.db import session_scope

MAX_CHARS = 60_000


def _annotations(name: str) -> types.ToolAnnotations:
    kind = tools.KINDS[name]
    return types.ToolAnnotations(readOnlyHint=kind == "read", destructiveHint=kind == "change",
                                 idempotentHint=kind == "read", openWorldHint=False)


def _call(user: str, name: str, args: dict) -> str:
    with tenancy.as_user(user), session_scope() as db:
        out = tools.run(db, name, args or {}, actor="mcp")
    return json.dumps(out, ensure_ascii=False, default=str)[:MAX_CHARS]


def build_server(user: str) -> Server:
    server: Server = Server("fitos", instructions=(
        "Fit-OS: a self-hosted gym coach. Tools read the person's training, plans, wearable, scale and labs, "
        "log sets and cardio, and change plans and today's workout. Read get_context before writing a plan."))

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return [types.Tool(name=t["name"], description=t["description"], inputSchema=t["input_schema"],
                           annotations=_annotations(t["name"])) for t in tools.specs()]

    @server.call_tool()
    async def call_tool(name: str, arguments: dict[str, Any]) -> list[types.TextContent]:
        if name not in tools.KINDS:
            raise ValueError(f"unknown tool {name}")
        try:
            text = await anyio.to_thread.run_sync(_call, user, name, arguments or {})
        except tools.ToolError as e:
            raise ValueError(str(e)) from e
        return [types.TextContent(type="text", text=text)]

    return server


async def _serve(user: str) -> None:
    from mcp.server.stdio import stdio_server

    server = build_server(user)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


def serve(user: str) -> None:
    anyio.run(_serve, user)
