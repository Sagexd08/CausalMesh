"""The environment an agent process starts with: its own account's credentials, nobody else's.

The `claude` connector used to start the CLI with `{**os.environ, ...}`. The
operator's `HOME` (and so `~/.claude/.credentials.json`), `ANTHROPIC_API_KEY`
and every other secret in the operator's shell went to every agent it
started, whoever that agent worked for.

`agent_environment` builds the environment from the inherited one with every
credential removed, then adds back only what the agent's own account names.
What counts as a credential is decided by name, and the rule errs towards
removing: a variable that is not a credential but looks like one costs an
agent a setting; a credential that does not look like one costs a person
their account.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping

from causalmesh.accounts.model import Account, AccountError

# Exact names that carry an identity or a login for an agent CLI or a model API.
CREDENTIAL_NAMES = frozenset(
    {
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_BASE_URL",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "CLAUDE_CONFIG_DIR",
        "CLAUDE_CODE_USE_BEDROCK",
        "CLAUDE_CODE_USE_VERTEX",
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "OPENAI_ORG_ID",
        "OPENAI_ORGANIZATION",
        "CODEX_HOME",
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_PROFILE",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "SSH_AUTH_SOCK",
        "CAUSALMESH_API_TOKEN",
        "CAUSALMESH_UPSTREAM_API_KEY",
        "CAUSALMESH_TOKENS_FILE",
    }
)

# Anything whose name says it is a secret.
CREDENTIAL_PATTERN = re.compile(
    r"(API_?KEY|_TOKEN$|^TOKEN$|SECRET|PASSWORD|PASSWD|CREDENTIAL|_AUTH$|PRIVATE_KEY|"
    r"^ANTHROPIC_|^CLAUDE_CODE_|^OPENAI_)",
    re.IGNORECASE,
)

# Identity variables that decide whose dotfiles a CLI reads.
HOME_NAMES = ("HOME", "USERPROFILE", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME")


def is_credential(name: str) -> bool:
    return name in CREDENTIAL_NAMES or bool(CREDENTIAL_PATTERN.search(name))


def scrubbed(environ: Mapping[str, str]) -> dict[str, str]:
    """`environ` with every credential removed. Identity variables are kept; see `agent_environment`."""
    return {k: v for k, v in environ.items() if not is_credential(k)}


def agent_environment(
    account: Account,
    *,
    agent_id: str,
    command: str,
    base: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """The environment for `command` run as `agent_id`, on `account`'s credentials only.

    Raises `AccountError` when the account has no credential `command` could
    use. Starting it anyway would let the CLI find a login of its own, which
    on a shared host is whoever's `HOME` the process inherited.
    """
    inherited = dict(os.environ if base is None else base)
    env = scrubbed(inherited)
    creds = account.credentials

    if creds.home is not None:
        home = str(creds.home)
        env["HOME"] = home
        env["USERPROFILE"] = home
        for name in HOME_NAMES[2:]:
            env.pop(name, None)

    usable = False
    if command == "claude":
        if creds.claude_config_dir is not None:
            env["CLAUDE_CONFIG_DIR"] = str(creds.claude_config_dir)
            usable = True
        if creds.anthropic_api_key_env:
            value = inherited.get(creds.anthropic_api_key_env, "").strip()
            if value:
                env["ANTHROPIC_API_KEY"] = value
                usable = True
        if creds.home is not None:
            usable = True
    elif command == "codex":
        if creds.openai_api_key_env:
            value = inherited.get(creds.openai_api_key_env, "").strip()
            if value:
                env["OPENAI_API_KEY"] = value
                usable = True
        if creds.home is not None:
            env["CODEX_HOME"] = str(creds.home / ".codex")
            usable = True
    else:
        usable = creds.home is not None

    if not usable:
        raise AccountError(
            f"account {account.account_id!r} has no credential for {command!r}: set "
            + (
                "credentials.claude_config_dir, credentials.anthropic_api_key_env or credentials.home"
                if command == "claude"
                else "credentials.openai_api_key_env or credentials.home"
                if command == "codex"
                else "credentials.home"
            )
            + "; it is never started on the operator's login"
        )

    if creds.claims_token_env:
        token = inherited.get(creds.claims_token_env, "").strip()
        if token:
            env["CAUSALMESH_CLAIMS_TOKEN"] = token
    env["CAUSALMESH_AGENT_ID"] = agent_id
    env["CAUSALMESH_ACCOUNT_ID"] = account.account_id
    return env
