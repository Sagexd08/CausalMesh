"""The `claude` connector starts an account-bound agent on that account's login only.

A fake `claude` on PATH prints the environment it was started with, so the
test sees exactly what a real CLI would have found.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from causalmesh.accounts import AccountBook
from causalmesh.connectors.process import ConnectorError, invoke, spec_for

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.name != "posix", reason="the fake CLI is a shell shebang script"),
]

FAKE_CLAUDE = f"""#!{sys.executable}
import json, os
print(json.dumps({{"result": json.dumps(dict(os.environ))}}))
"""


@pytest.fixture
def fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "claude"
    script.write_text(FAKE_CLAUDE, encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "operators-key")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "operators-oauth")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/home/operator/.claude")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    return workspace


BOOK = AccountBook.from_dict(
    {
        "version": 1,
        "accounts": [
            {
                "id": "sohom",
                "agents": ["agent_a"],
                "credentials": {"claude_config_dir": "/srv/sohom/.claude"},
            },
            {
                "id": "rohit",
                "agents": ["lead"],
                "credentials": {"claude_config_dir": "/srv/rohit/.claude"},
            },
        ],
    }
)


def _run(workspace: Path, **kwargs: object) -> dict[str, str]:
    result = asyncio.run(invoke(spec_for("claude"), "hi", workspace=workspace, **kwargs))  # type: ignore[arg-type]
    return json.loads(result.reply)


def test_teammates_agent_gets_its_own_login_and_none_of_the_operators(fake_claude: Path) -> None:
    env = _run(fake_claude, account=BOOK.get("rohit"), agent_id="lead")
    assert env["CLAUDE_CONFIG_DIR"] == "/srv/rohit/.claude"
    assert "ANTHROPIC_API_KEY" not in env
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env
    assert env["CAUSALMESH_AGENT_ID"] == "lead"


def test_an_agent_cannot_run_on_another_accounts_credentials(fake_claude: Path) -> None:
    with pytest.raises(ConnectorError, match="never runs on another account"):
        _run(fake_claude, account=BOOK.get("sohom"), agent_id="lead")


def test_env_cannot_smuggle_a_credential_back(fake_claude: Path) -> None:
    with pytest.raises(ConnectorError, match="may not set credentials"):
        _run(
            fake_claude,
            account=BOOK.get("rohit"),
            agent_id="lead",
            env={"ANTHROPIC_API_KEY": "operators-key"},
        )


def test_without_an_account_the_old_behaviour_is_unchanged(fake_claude: Path) -> None:
    """Single-user mode inherits the environment, as before; documented, not hidden."""
    assert _run(fake_claude)["ANTHROPIC_API_KEY"] == "operators-key"
