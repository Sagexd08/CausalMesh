"""Protocol 1, `account-boundary`: an agent acts only as its own account.

What it refuses, when an accounts file is in force:

- an agent that claims an account it is not in (`CAUSALMESH_ACCOUNT_ID` set
  by `accounts exec` disagrees with the file), or an agent with no account;
- any tool call that reads or writes another account's credential location
  (its Claude config directory, its home's `.claude`, `.claude.json` and
  `.codex`, its key file);
- a shell command that names another account's credential location, expands
  another account's key variable, points `CLAUDE_CONFIG_DIR`, `HOME` or a
  provider key variable at anything but its own, or runs
  `causalmesh accounts exec` for another account.

That last set is how a session "calls someone else's Claude": not through
CausalMesh, but by starting `claude` with another person's login. Without an
accounts file the protocol abstains.
"""

from __future__ import annotations

import os
from pathlib import Path

from causalmesh.accounts import Account
from causalmesh.enforcement.core import Decision, EnforcementContext, ToolCall
from causalmesh.enforcement.shell import analyse

NAME = "account-boundary"
_SWITCH_VARIABLES = {
    "CLAUDE_CONFIG_DIR",
    "HOME",
    "USERPROFILE",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "OPENAI_API_KEY",
    "CODEX_HOME",
}


def _norm(path: str | Path, cwd: Path) -> str:
    p = Path(os.path.expanduser(str(path)))
    if not p.is_absolute():
        p = cwd / p
    try:
        return str(p.resolve())
    except OSError:
        return os.path.normpath(str(p))


def _protected_locations(account: Account) -> list[str]:
    creds = account.credentials
    out: list[Path] = []
    if creds.claude_config_dir is not None:
        out.append(creds.claude_config_dir)
    if creds.upstream_api_key_file is not None:
        out.append(creds.upstream_api_key_file)
    if creds.home is not None:
        out += [
            creds.home / ".claude",
            creds.home / ".claude.json",
            creds.home / ".codex",
            creds.home / ".config" / "claude",
            creds.home / ".causalmesh",
        ]
    return [_norm(p, Path("/")) for p in out]


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


class AccountBoundaryProtocol:
    name = NAME

    def evaluate(self, call: ToolCall, context: EnforcementContext) -> Decision | None:
        book = context.accounts
        if book is None:
            return None
        own = book.account_of(call.agent_id)
        if own is None:
            return self._refuse(
                "no-account",
                f"agent {call.agent_id!r} belongs to no account; with accounts in force every "
                "agent needs one, so its actions run on its own credentials",
            )
        if call.account_id is not None and call.account_id != own.account_id:
            return self._refuse(
                "wrong-account",
                f"agent {call.agent_id!r} is in account {own.account_id!r} but this session "
                f"says {call.account_id!r}",
            )

        others = [a for a in book.accounts if a.account_id != own.account_id]
        protected = [(a.account_id, loc) for a in others for loc in _protected_locations(a)]

        for path in (*call.reads, *call.writes):
            resolved = _norm(path, call.cwd)
            for owner, loc in protected:
                if _inside(resolved, loc):
                    return self._refuse(
                        "foreign-credential",
                        f"{call.tool} of {path} touches account {owner!r}'s credentials; "
                        f"agent {call.agent_id!r} runs on account {own.account_id!r} only",
                    )

        if call.command is not None:
            return self._shell(call, own, others, protected)
        return Decision(True, NAME, "own-account", f"runs on account {own.account_id!r}")

    def _shell(
        self,
        call: ToolCall,
        own: Account,
        others: list[Account],
        protected: list[tuple[str, str]],
    ) -> Decision | None:
        assert call.command is not None
        analysis = analyse(call.command)
        if analysis.parse_error is not None:
            return None  # the execution boundary refuses an unparsable line
        expanded_home = os.path.expanduser("~")
        for word in analysis.words:
            candidate = word
            if candidate.startswith("$HOME") or candidate.startswith("${HOME}"):
                candidate = expanded_home + candidate.split("}", 1)[-1].replace("$HOME", "", 1)
            if "/" not in candidate and not candidate.startswith("~"):
                continue
            resolved = _norm(candidate, call.cwd)
            for owner, loc in protected:
                if _inside(resolved, loc):
                    return self._refuse(
                        "foreign-credential",
                        f"the command names account {owner!r}'s credential location; agent "
                        f"{call.agent_id!r} runs on account {own.account_id!r} only",
                    )
        foreign_vars = {
            name: a.account_id
            for a in others
            for name in (
                a.credentials.upstream_api_key_env,
                a.credentials.anthropic_api_key_env,
                a.credentials.openai_api_key_env,
                a.credentials.claims_token_env,
            )
            if name
        }
        for variable in analysis.variables:
            if variable in foreign_vars:
                return self._refuse(
                    "foreign-credential",
                    f"the command reads ${variable}, account {foreign_vars[variable]!r}'s key",
                )
        own_values = {
            str(p)
            for p in (own.credentials.claude_config_dir, own.credentials.home)
            if p is not None
        }
        for name, value in analysis.assignments:
            if name in _SWITCH_VARIABLES and _norm(value, call.cwd) not in {
                _norm(v, call.cwd) for v in own_values
            }:
                return self._refuse(
                    "credential-switch",
                    f"the command sets {name}, which switches whose login or key an agent CLI "
                    f"uses; agent {call.agent_id!r} runs on account {own.account_id!r} only",
                )
        words = list(analysis.words)
        for index in range(len(words) - 2):
            if words[index : index + 2] == ["accounts", "exec"]:
                target = words[index + 2]
                if target != own.account_id:
                    return self._refuse(
                        "credential-switch",
                        f"`causalmesh accounts exec {target}` would run on another account",
                    )
        return Decision(True, NAME, "own-account", f"runs on account {own.account_id!r}")

    @staticmethod
    def _refuse(rule: str, reason: str) -> Decision:
        return Decision(False, NAME, rule, reason)
