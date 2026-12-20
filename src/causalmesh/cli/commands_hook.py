"""`causalmesh hook` - harness hooks that put the enforcement layer in front of an agent's tools.

`causalmesh hook claude-code` is a Claude Code PreToolUse hook. Wire it for
every tool (matcher `*`) in `.claude/settings.json`:

    {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [
        {"type": "command", "command": "causalmesh hook claude-code"}]}]}}

It reads the payload on stdin, builds the call, runs every protocol the
contract names, prints the `deny` decision on refusal and nothing on allow
(Claude Code's own permission rules stay in charge), and always exits 0.
Anything that goes wrong inside it is a refusal with a reason.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Annotated

import typer

app = typer.Typer(help="Harness hooks backed by the enforcement layer.", no_args_is_help=True)


@app.command("claude-code")
def claude_code_command(
    agent: Annotated[
        str | None,
        typer.Option(
            "--agent",
            help="Agent id. Defaults to CAUSALMESH_AGENT_ID (set by `causalmesh accounts exec`).",
        ),
    ] = None,
    accounts_file: Annotated[
        Path | None,
        typer.Option(
            "--accounts", help="Accounts file (default: CAUSALMESH_ACCOUNTS_FILE, or found)."
        ),
    ] = None,
) -> None:
    """Claude Code PreToolUse hook: refuse a tool call any enforcement protocol refuses."""
    from causalmesh.enforcement.claude_code import (
        PayloadError,
        deny_output,
        identity,
        render,
        tool_call_from_payload,
    )

    def refuse(reason: str) -> None:
        sys.stdout.write(deny_output(f"causalmesh hook: {reason}") + "\n")
        raise typer.Exit(0)

    try:
        payload = json.loads(sys.stdin.read() or "null")
    except (ValueError, UnicodeDecodeError) as exc:
        refuse(f"stdin is not JSON ({exc}); refusing the tool call")
        return
    cwd = (
        Path(payload["cwd"])
        if isinstance(payload, dict) and isinstance(payload.get("cwd"), str)
        else Path.cwd()
    )
    try:
        from causalmesh.enforcement.runtime import build_context

        context, layer = build_context(cwd, accounts_file=accounts_file)
    except Exception as exc:  # noqa: BLE001 - any broken file is a refusal
        refuse(f"the enforcement configuration could not be loaded ({exc}); refusing it")
        return
    if context.contract is None:
        refuse(f"no causalmesh.yaml at or above {cwd}, so nothing can be checked; refusing it")
        return
    agent_id, account_id = identity(
        os.environ, agent, accounts_in_force=context.accounts is not None
    )
    if agent_id is None:
        refuse(
            "accounts are in force but this session has no agent identity; start it with "
            "`causalmesh accounts exec ACCOUNT --agent AGENT -- claude`"
        )
        return
    try:
        call = tool_call_from_payload(
            payload, agent_id=agent_id, account_id=account_id, default_cwd=cwd
        )
    except PayloadError as exc:
        refuse(f"{exc}; refusing the tool call")
        return
    try:
        decision = layer.evaluate(call, context)
    finally:
        if context.registry is not None:
            context.registry.close()
    out = render(decision)
    if out:
        sys.stdout.write(out + "\n")
    raise typer.Exit(0)
