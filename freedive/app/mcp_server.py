"""FreeDive as a tool for another AI (Claude, ChatGPT/Codex, Cursor...), by MCP over stdio.

The other AI starts this file; it only talks to the FreeDive that is open on
this PC, when the user turned "other AIs" on in Settings. Requests show in
FreeDive's history like the user's own, and FreeDive itself asks the user, in
its window, before it sends, deletes or pays: no tool here can answer that.

    claude mcp add freedive -- <FreeDive>/runtime/Scripts/python.exe <FreeDive>/app/mcp_server.py
"""

from __future__ import annotations

import asyncio
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Literal

HOME = Path(os.environ.get("FREEDIVE_HOME") or Path(__file__).resolve().parent.parent)
DOOR = HOME / "data" / "agents.json"  # the open app's address, there only while the user allows it
CLOSED = ("FreeDive is not open, or the user has not allowed other AIs. Ask them to open FreeDive and turn on "
          "Settings > Other AIs.")


def ask_app(op: str, **args) -> dict:
    try:
        door = json.loads(DOOR.read_text(encoding="utf-8"))
        port, token = int(door["port"]), str(door["token"])
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError(CLOSED) from None
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/agent", method="POST",
                                 data=json.dumps({"op": op, **args}).encode(),
                                 headers={"X-FD-Agent": token, "Content-Type": "application/json"})
    # Never through a proxy: this is the same PC.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=70) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            why = json.loads(e.read()).get("error")
        except ValueError:
            why = None
        raise ValueError(why or CLOSED) from None
    except OSError:
        raise ValueError(CLOSED) from None


def build():
    from mcp.server.fastmcp import FastMCP

    m = FastMCP("freedive", instructions=(
        "FreeDive operates the user's Windows or Linux PC: it looks at the screen, clicks and types. Start with "
        "freedive_run, then call freedive_status until it is finished. Send one whole goal, not single clicks. "
        "When a status says it waits for the user, tell them to answer in the FreeDive window; you cannot answer."))

    @m.tool()
    async def freedive_run(request: str, mode: Literal["dry-run", "background", "drive"] = "dry-run",
                           app: str | None = None) -> dict:
        """Ask FreeDive to do a task on the user's PC, in plain words. dry-run only shows the plan;
        background works inside one open app (give its program, e.g. "notepad.exe"); drive uses the
        user's real mouse and keyboard. Returns a ticket for freedive_status."""
        return await asyncio.to_thread(ask_app, "run", text=request, mode=mode, app=app)

    @m.tool()
    async def freedive_status(ticket: int, wait_seconds: int = 30) -> dict:
        """What happened since that ticket: finished or not, the steps, the reply, and what waits for
        the user's answer. Waits up to wait_seconds (at most 50) for it to finish."""
        return await asyncio.to_thread(ask_app, "status", ticket=ticket, wait=wait_seconds)

    @m.tool()
    async def freedive_routines() -> dict:
        """The routines the user saved or taught. Run one with freedive_run("run the routine NAME")."""
        return await asyncio.to_thread(ask_app, "routines")

    @m.tool()
    async def freedive_stop() -> dict:
        """Stop what FreeDive is doing now."""
        return await asyncio.to_thread(ask_app, "stop")

    return m


if __name__ == "__main__":
    build().run()
