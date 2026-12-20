"""`causalmesh hook claude-code`, run as Claude Code would run it: a subprocess, a payload on stdin.

Covers the acceptance tests the 2026-10-12 audit wrote for backlog (a), (b),
(h) and (j) against the native hook.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from causalmesh.claims import ClaimRegistry

pytestmark = [pytest.mark.integration]

SRC = Path(__file__).resolve().parents[2] / "src"

CONTRACT = """\
version: 1
roles:
  - agent_id: alice
    owns: [src/alice/]
  - agent_id: bob
    owns: [src/bob/]
policy:
  arm: C3
enforcement:
  claims:
    database: .causalmesh/claims.sqlite
"""


def hook(
    workspace: Path,
    payload: object,
    *,
    agent: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> dict | None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("CAUSALMESH_")}
    env["PYTHONPATH"] = f"{SRC}{os.pathsep}{env.get('PYTHONPATH', '')}"
    if agent:
        env["CAUSALMESH_AGENT_ID"] = agent
    env.update(extra_env or {})
    stdin = payload if isinstance(payload, str) else json.dumps(payload)
    result = subprocess.run(
        [sys.executable, "-m", "causalmesh", "hook", "claude-code"],
        input=stdin,
        capture_output=True,
        text=True,
        cwd=workspace,
        env=env,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout) if result.stdout.strip() else None


def denied(out: dict | None) -> str | None:
    if out is None:
        return None
    decision = out["hookSpecificOutput"]
    assert decision["permissionDecision"] == "deny"
    assert decision["permissionDecisionReason"]
    return decision["permissionDecisionReason"]


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    (tmp_path / "causalmesh.yaml").write_text(CONTRACT, encoding="utf-8")
    (tmp_path / ".causalmesh").mkdir()
    ClaimRegistry(tmp_path / ".causalmesh" / "claims.sqlite").close()
    return tmp_path


def write(path: str, tool: str = "Write", field: str = "file_path") -> dict:
    return {"tool_name": tool, "tool_input": {field: path}}


def test_allow_prints_nothing_so_claude_codes_own_permissions_stay_in_charge(
    workspace: Path,
) -> None:
    assert hook(workspace, write("src/alice/a.py"), agent="alice") is None


def test_two_sessions_are_two_agents(workspace: Path) -> None:
    """(j): identity comes from the operator's environment, not the tool input."""
    assert hook(workspace, write("src/alice/a.py"), agent="alice") is None
    assert "owned by 'alice'" in denied(hook(workspace, write("src/alice/a.py"), agent="bob"))


@pytest.mark.parametrize(
    "payload",
    [
        write("src/bob/b.py", "MultiEdit"),
        write("src/bob/n.ipynb", "NotebookEdit", "notebook_path"),
        {"tool_name": "Bash", "tool_input": {"command": "echo x > src/bob/b.py"}},
        {"tool_name": "Bash", "tool_input": {"command": "sed -i s/a/b/ src/bob/b.py"}},
    ],
)
def test_every_write_tool_is_gated(workspace: Path, payload: dict) -> None:
    """(b): MultiEdit, NotebookEdit and Bash writes are checked, not waved through."""
    assert denied(hook(workspace, payload, agent="alice"))


def test_another_sessions_live_lease_refuses_the_write(workspace: Path) -> None:
    """(a): the hook consults the shared claim registry, on the leases' own clock."""
    import time

    reg = ClaimRegistry(workspace / ".causalmesh" / "claims.sqlite")
    reg.acquire(
        claim_id="c1",
        path="shared.py",
        agent_id="alice",
        run_id="shared",
        now_us=time.time_ns() // 1000,
        duration_us=600_000_000,
    )
    reason = denied(hook(workspace, write("shared.py"), agent="bob"))
    assert "alice" in reason and "shared.py" in reason
    assert hook(workspace, write("shared.py"), agent="alice") is None
    assert len(reg.denials(run_id="shared")) == 1
    reg.close()
    # Control: with the registry gone, bob is allowed.
    (workspace / ".causalmesh" / "claims.sqlite").unlink()
    assert hook(workspace, write("shared.py"), agent="bob") is None


@pytest.mark.parametrize(
    "stdin", ["not json", "[]", '{"tool_input": {}}', '{"tool_name": "Write"}']
)
def test_bad_input_is_refused_with_a_reason(workspace: Path, stdin: str) -> None:
    """(h), natively: every failure is an explicit deny, never a silent pass."""
    assert denied(hook(workspace, stdin, agent="alice"))


def test_no_contract_is_refused(tmp_path: Path) -> None:
    assert "no causalmesh.yaml" in denied(hook(tmp_path, write("a.py"), agent="alice"))


def test_with_accounts_a_session_without_identity_is_refused(workspace: Path) -> None:
    (workspace / "causalmesh.accounts.yaml").write_text(
        "version: 1\naccounts:\n  - id: s\n    agents: [alice]\n  - id: r\n    agents: [bob]\n",
        encoding="utf-8",
    )
    assert "no agent identity" in denied(hook(workspace, write("src/alice/a.py")))
    assert (
        hook(
            workspace,
            write("src/alice/a.py"),
            agent="alice",
            extra_env={"CAUSALMESH_ACCOUNT_ID": "s"},
        )
        is None
    )
    assert "wrong-account" in denied(
        hook(
            workspace,
            write("src/alice/a.py"),
            agent="alice",
            extra_env={"CAUSALMESH_ACCOUNT_ID": "r"},
        )
    )
