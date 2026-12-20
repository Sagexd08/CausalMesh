"""Accounts: the file's invariants, the usage meter, and the agent environment.

The incident these pin: on a shared VPS a teammate's agents ran on the
operator's Claude login, because the connector passed the operator's whole
environment through and `serve` forwarded every call with one key.
"""

from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path
from typing import ClassVar

import pytest

from causalmesh.accounts import (
    AccountBook,
    AccountError,
    UsageMeter,
    agent_environment,
    is_credential,
    scrubbed,
    tokens_from_completion,
)

pytestmark = pytest.mark.unit


def _book(*accounts: dict[str, object]) -> AccountBook:
    return AccountBook.from_dict({"version": 1, "accounts": list(accounts)})


SOHOM = {
    "id": "sohom",
    "agents": ["agent_a"],
    "credentials": {"upstream_api_key_env": "SOHOM_KEY", "claude_config_dir": "/srv/sohom/.claude"},
}
ROHIT = {
    "id": "rohit",
    "agents": ["lead"],
    "credentials": {"upstream_api_key_env": "ROHIT_KEY", "claude_config_dir": "/srv/rohit/.claude"},
    "limits": {"requests_per_day": 2, "tokens_per_day": 100, "usd_per_day": "1.50"},
}


class TestInvariants:
    def test_each_agent_resolves_to_its_own_account(self) -> None:
        book = _book(SOHOM, ROHIT)
        assert book.require("agent_a").account_id == "sohom"
        assert book.require("lead").account_id == "rohit"

    def test_an_agent_with_no_account_is_refused_not_defaulted(self) -> None:
        with pytest.raises(AccountError, match="belongs to no account"):
            _book(SOHOM).require("stranger")

    def test_an_agent_in_two_accounts_is_refused(self) -> None:
        with pytest.raises(AccountError, match="exactly one account"):
            _book(SOHOM, {**ROHIT, "agents": ["agent_a"]})

    @pytest.mark.parametrize(
        "shared",
        [
            {"upstream_api_key_env": "SOHOM_KEY"},
            {"claude_config_dir": "/srv/sohom/.claude"},
            {"claude_config_dir": "/srv/sohom/.claude/"},
        ],
    )
    def test_two_accounts_on_one_credential_are_refused(self, shared: dict[str, str]) -> None:
        """The VPS incident: two people, one Claude login."""
        with pytest.raises(AccountError, match="belongs to one account"):
            _book(SOHOM, {"id": "rohit", "agents": ["lead"], "credentials": shared})

    def test_a_key_in_place_of_an_env_name_is_refused(self) -> None:
        with pytest.raises(AccountError, match="never the key itself"):
            _book(
                {"id": "x", "agents": ["a"], "credentials": {"upstream_api_key_env": "sk-ant-123"}}
            )

    def test_float_money_is_refused(self) -> None:
        with pytest.raises(AccountError, match="never a float"):
            _book({"id": "x", "agents": ["a"], "limits": {"usd_per_day": 1.5}})

    @pytest.mark.parametrize(
        "bad",
        [
            {"id": "x", "agents": ["a"], "password": "p"},
            {"id": "x", "agents": ["a"], "credentials": {"api_key": "sk"}},
            {"id": "x", "agents": []},
            {"id": "", "agents": ["a"]},
            {"id": "x", "agents": ["a", "a"]},
            {"id": "x", "agents": ["a"], "limits": {"requests_per_day": -1}},
        ],
    )
    def test_malformed_entries_are_refused(self, bad: dict[str, object]) -> None:
        with pytest.raises(AccountError):
            _book(bad)

    def test_load_and_find(self, tmp_path: Path) -> None:
        (tmp_path / "causalmesh.accounts.yaml").write_text(
            "version: 1\naccounts:\n  - id: me\n    agents: [a]\n", encoding="utf-8"
        )
        nested = tmp_path / "x" / "y"
        nested.mkdir(parents=True)
        found = AccountBook.find(nested)
        assert found is not None and found.require("a").account_id == "me"


class TestKeys:
    def test_key_comes_from_the_accounts_own_env_var(self) -> None:
        book = _book(SOHOM, ROHIT)
        env = {"SOHOM_KEY": "s-key", "ROHIT_KEY": "r-key"}
        assert book.require("lead").upstream_api_key(env) == "r-key"
        assert book.require("agent_a").upstream_api_key(env) == "s-key"

    def test_a_missing_key_is_none_never_anothers(self) -> None:
        assert _book(SOHOM, ROHIT).require("lead").upstream_api_key({"SOHOM_KEY": "s"}) is None

    @pytest.mark.skipif(os.name != "posix", reason="mode bits are POSIX")
    def test_a_world_readable_key_file_is_refused(self, tmp_path: Path) -> None:
        key = tmp_path / "key"
        key.write_text("secret\n", encoding="utf-8")
        key.chmod(0o644)
        book = _book(
            {"id": "x", "agents": ["a"], "credentials": {"upstream_api_key_file": str(key)}}
        )
        with pytest.raises(AccountError, match="chmod 600"):
            book.require("a").upstream_api_key({})
        key.chmod(0o600)
        assert book.require("a").upstream_api_key({}) == "secret"


class TestUsage:
    def test_requests_limit_refuses_the_call_after_the_last(self) -> None:
        rohit = _book(ROHIT).require("lead")
        meter = UsageMeter(clock=lambda: 1_766_000_000.0)
        assert meter.admit(rohit).allowed
        assert meter.admit(rohit).allowed
        refused = meter.admit(rohit)
        assert not refused.allowed and refused.limit == "requests_per_day"
        assert refused.rule == "account-limit"

    def test_one_accounts_usage_does_not_touch_anothers(self) -> None:
        book = _book(SOHOM, ROHIT)
        meter = UsageMeter()
        meter.admit(book.require("lead"))
        meter.settle(book.require("lead"), tokens=500)
        assert meter.snapshot("sohom").tokens == 0
        assert meter.admit(book.require("agent_a")).allowed

    def test_tokens_and_dollars_limits(self) -> None:
        rohit = _book(ROHIT).require("lead")
        meter = UsageMeter()
        meter.admit(rohit)
        meter.settle(rohit, tokens=100)
        assert meter.admit(rohit).limit == "tokens_per_day"
        meter2 = UsageMeter()
        meter2.admit(rohit)
        meter2.settle(rohit, usd=Decimal("1.50"))
        assert meter2.admit(rohit).limit == "usd_per_day"

    def test_float_dollars_are_refused(self) -> None:
        rohit = _book(ROHIT).require("lead")
        with pytest.raises(TypeError):
            UsageMeter().settle(rohit, usd=1.5)  # type: ignore[arg-type]

    def test_a_new_utc_day_is_a_new_allowance(self) -> None:
        now = [1_766_000_000.0]
        rohit = _book(ROHIT).require("lead")
        meter = UsageMeter(clock=lambda: now[0])
        meter.admit(rohit)
        meter.admit(rohit)
        assert not meter.admit(rohit).allowed
        now[0] += 86_400
        assert meter.admit(rohit).allowed

    def test_usage_survives_a_restart(self, tmp_path: Path) -> None:
        rohit = _book(ROHIT).require("lead")
        db = tmp_path / "usage.sqlite"
        first = UsageMeter(db)
        first.admit(rohit)
        first.admit(rohit)
        first.close()
        assert not UsageMeter(db).admit(rohit).allowed

    def test_tokens_from_completion(self) -> None:
        assert tokens_from_completion({"usage": {"total_tokens": 7}}) == 7
        assert tokens_from_completion({"usage": {"prompt_tokens": 3, "completion_tokens": 4}}) == 7
        assert tokens_from_completion({"usage": {}}) is None
        assert tokens_from_completion({}) is None


class TestAgentEnvironment:
    OPERATOR_ENV: ClassVar[dict[str, str]] = {
        "PATH": "/usr/bin",
        "HOME": "/home/sohom",
        "ANTHROPIC_API_KEY": "operators-key",
        "CLAUDE_CODE_OAUTH_TOKEN": "operators-oauth",
        "CLAUDE_CONFIG_DIR": "/home/sohom/.claude",
        "GITHUB_TOKEN": "gh",
        "MY_SERVICE_SECRET": "s",
        "ROHIT_ANTHROPIC": "rohits-key",
        "LANG": "C.UTF-8",
    }

    def test_no_operator_credential_reaches_a_teammates_agent(self) -> None:
        book = _book(
            {
                "id": "rohit",
                "agents": ["lead"],
                "credentials": {
                    "claude_config_dir": "/srv/rohit/.claude",
                    "home": "/srv/rohit",
                    "anthropic_api_key_env": "ROHIT_ANTHROPIC",
                },
            }
        )
        env = agent_environment(
            book.require("lead"), agent_id="lead", command="claude", base=self.OPERATOR_ENV
        )
        assert env["CLAUDE_CONFIG_DIR"] == "/srv/rohit/.claude"
        assert env["HOME"] == "/srv/rohit"
        assert env["ANTHROPIC_API_KEY"] == "rohits-key"
        assert "CLAUDE_CODE_OAUTH_TOKEN" not in env
        assert "GITHUB_TOKEN" not in env and "MY_SERVICE_SECRET" not in env
        assert "operators" not in " ".join(env.values())
        assert env["CAUSALMESH_AGENT_ID"] == "lead"
        assert env["CAUSALMESH_ACCOUNT_ID"] == "rohit"
        assert env["PATH"] == "/usr/bin" and env["LANG"] == "C.UTF-8"

    def test_an_account_with_no_claude_credential_is_refused(self) -> None:
        book = _book(
            {"id": "rohit", "agents": ["lead"], "credentials": {"upstream_api_key_env": "K"}}
        )
        with pytest.raises(AccountError, match="never started on the operator's login"):
            agent_environment(
                book.require("lead"), agent_id="lead", command="claude", base=self.OPERATOR_ENV
            )

    def test_scrub_rules(self) -> None:
        assert is_credential("ANTHROPIC_API_KEY") and is_credential("my_api_key")
        assert is_credential("DB_PASSWORD") and is_credential("FOO_TOKEN")
        assert not is_credential("PATH") and not is_credential("TOKENIZERS_PARALLELISM")
        assert scrubbed({"PATH": "p", "OPENAI_API_KEY": "k"}) == {"PATH": "p"}
