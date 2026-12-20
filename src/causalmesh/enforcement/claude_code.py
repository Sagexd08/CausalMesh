"""Claude Code's PreToolUse hook, natively: payload in, decision out.

Replaces the shell adapter's mapping (`docs/examples/claude-pretooluse.sh`),
which checked `Write` and `Edit` only, under the one identity `claude-code`.
This reads every file tool (`Write`, `Edit`, `MultiEdit`, `NotebookEdit`,
`Read`, `Grep`, `Glob`, `LS`), `Bash`, and `WebFetch`, and takes the agent's
identity from `CAUSALMESH_AGENT_ID` (set by `causalmesh accounts exec`, or by
the operator in the session's environment), never from the tool input the
agent itself writes.

On allow it prints nothing and exits 0, which leaves Claude Code's own
permission rules in charge: answering `allow` would auto-approve the call
and skip the user's permission prompt, so the hook would widen what an
agent may do rather than narrow it. On refusal it prints the `deny`
decision with the reason. Every failure inside the hook is a refusal.
"""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Mapping
from pathlib import Path

from causalmesh.enforcement.core import Decision, ToolCall

FILE_WRITE_TOOLS = {"Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path"}
NOTEBOOK_TOOLS = {"NotebookEdit": "notebook_path"}
FILE_READ_TOOLS = {"Read": "file_path", "Grep": "path", "Glob": "path", "LS": "path"}
SHELL_TOOLS = {"Bash"}
FETCH_TOOLS = {"WebFetch": "url"}

LEGACY_AGENT_ID = "claude-code"


class PayloadError(ValueError):
    """The hook input is not a PreToolUse payload this adapter can read."""


def tool_call_from_payload(
    payload: object,
    *,
    agent_id: str,
    account_id: str | None,
    default_cwd: Path,
) -> ToolCall:
    if not isinstance(payload, Mapping):
        raise PayloadError("the hook input is not a JSON object")
    tool = payload.get("tool_name")
    if not isinstance(tool, str) or not tool:
        raise PayloadError("the hook input has no tool_name")
    tool_input = payload.get("tool_input") or {}
    if not isinstance(tool_input, Mapping):
        raise PayloadError("tool_input is not an object")
    cwd_value = payload.get("cwd")
    cwd = Path(cwd_value) if isinstance(cwd_value, str) and cwd_value else default_cwd

    def _field(name: str, *, required: bool) -> str | None:
        value = tool_input.get(name)
        if isinstance(value, str) and value:
            return value
        if required:
            raise PayloadError(f"{tool} call carries no tool_input.{name}, so it cannot be checked")
        return None

    writes: tuple[str, ...] = ()
    reads: tuple[str, ...] = ()
    command: str | None = None
    hosts: tuple[str, ...] = ()
    if tool in FILE_WRITE_TOOLS:
        writes = (str(_field(FILE_WRITE_TOOLS[tool], required=True)),)
    elif tool in NOTEBOOK_TOOLS:
        writes = (str(_field(NOTEBOOK_TOOLS[tool], required=True)),)
    elif tool in FILE_READ_TOOLS:
        path = _field(FILE_READ_TOOLS[tool], required=False)
        reads = (path,) if path else ()
    elif tool in SHELL_TOOLS:
        command = _field("command", required=True)
    elif tool in FETCH_TOOLS:
        url = _field(FETCH_TOOLS[tool], required=True)
        host = urllib.parse.urlsplit(url or "").hostname
        if not host:
            raise PayloadError(f"{tool} url has no host")
        hosts = (host,)
    return ToolCall(
        agent_id=agent_id,
        account_id=account_id,
        tool=tool,
        cwd=cwd,
        writes=writes,
        reads=reads,
        command=command,
        hosts=hosts,
        raw=dict(payload),
    )


def identity(
    environ: Mapping[str, str], option: str | None, *, accounts_in_force: bool
) -> tuple[str | None, str | None]:
    """`(agent_id, account_id)` from the operator, never from the agent's own tool input.

    With accounts in force an agent with no identity is refused (returns
    `None`): the legacy shared identity would make every session one agent.
    """
    agent = option or environ.get("CAUSALMESH_AGENT_ID") or None
    account = environ.get("CAUSALMESH_ACCOUNT_ID") or None
    if agent is None and not accounts_in_force:
        agent = LEGACY_AGENT_ID
    return agent, account


def deny_output(reason: str) -> str:
    return json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }
    )


def render(decision: Decision) -> str:
    """What the hook prints: nothing to allow (defer to Claude Code), the deny JSON to refuse."""
    if decision.allowed:
        return ""
    return deny_output(f"causalmesh [{decision.protocol}/{decision.rule}]: {decision.reason}")
