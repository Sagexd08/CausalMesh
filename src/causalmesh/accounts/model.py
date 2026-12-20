"""Accounts: who pays for an agent's model calls, separate from what agents share.

A team on one host shares *context*: the contract, the signed chain, the claim
registry. It must not share *credentials* or *usage*. Before this module,
`causalmesh serve` forwarded every agent's chat call with one
`--upstream-api-key`, and the `claude` connector started the CLI with the
operator's whole environment, `HOME` included. On a shared VPS that meant a
teammate's agents ran on whoever started the process: their Claude login,
their API key, their usage limits. Both people's sessions ran out together.

An account is the unit that owns a credential and a usage allowance. Every
agent belongs to at most one account, and three invariants are checked when
the file is loaded, not when a call is made:

1. **An agent has one account.** Two accounts naming the same agent is an
   error, so there is never a choice to make about whose credential to use.
2. **A credential source has one account.** Two accounts naming the same
   environment variable, key file, Claude config directory or home directory
   is an error. This is the invariant the VPS incident broke: two people, one
   Claude login.
3. **No fallback.** An agent with no account, or an account with no
   credential for the call being made, is refused. It is never handed the
   operator's credential "for now".

The file holds no secrets. It names *where* each account's credential lives
(an environment variable, a file the account's owner controls, a Claude
config directory), so it can be read, reviewed and committed like the
contract. A key file is refused if its mode lets anyone but its owner read it.
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import yaml

ACCOUNT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")

DEFAULT_FILENAME = "causalmesh.accounts.yaml"


class AccountError(ValueError):
    """The accounts file is malformed, or an agent has no usable account."""


@dataclass(frozen=True)
class AccountLimits:
    """How much one account may use in one UTC day. `None` is unlimited.

    `usd_per_day` is a `Decimal` (AGENTS.md: money is never a float). It is
    enforced only where a cost is reported (the `claude` connector reports
    one); the chat path reports tokens, not dollars.
    """

    requests_per_day: int | None = None
    tokens_per_day: int | None = None
    usd_per_day: Decimal | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if self.requests_per_day is not None:
            out["requests_per_day"] = self.requests_per_day
        if self.tokens_per_day is not None:
            out["tokens_per_day"] = self.tokens_per_day
        if self.usd_per_day is not None:
            out["usd_per_day"] = str(self.usd_per_day)
        return out


@dataclass(frozen=True)
class AccountCredentials:
    """Where an account's credentials live. Never the credentials themselves."""

    # Chat forwarding through `causalmesh serve`: the upstream API key.
    upstream_api_key_env: str | None = None
    upstream_api_key_file: Path | None = None
    # Agent CLIs (`claude -p`, `codex exec`): the account's own login.
    claude_config_dir: Path | None = None
    home: Path | None = None
    # Provider keys handed to an agent CLI under the name the CLI reads.
    anthropic_api_key_env: str | None = None
    openai_api_key_env: str | None = None
    # This account's token for the claims coordinator (`serve --claims-db`).
    claims_token_env: str | None = None

    def sources(self) -> list[tuple[str, str]]:
        """Each credential source as `(kind, normalised identity)`, for the uniqueness check."""
        out: list[tuple[str, str]] = []
        for name in (
            self.upstream_api_key_env,
            self.anthropic_api_key_env,
            self.openai_api_key_env,
            self.claims_token_env,
        ):
            if name:
                out.append(("environment variable", name))
        for path in (self.upstream_api_key_file, self.claude_config_dir, self.home):
            if path is not None:
                out.append(("path", _normal(path)))
        return out

    def to_dict(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for key in (
            "upstream_api_key_env",
            "upstream_api_key_file",
            "claude_config_dir",
            "home",
            "anthropic_api_key_env",
            "openai_api_key_env",
            "claims_token_env",
        ):
            value = getattr(self, key)
            if value is not None:
                out[key] = str(value)
        return out


@dataclass(frozen=True)
class Account:
    """One person's (or one team's) credentials and allowance, and the agents that use them."""

    account_id: str
    agents: frozenset[str]
    credentials: AccountCredentials = field(default_factory=AccountCredentials)
    limits: AccountLimits = field(default_factory=AccountLimits)

    def upstream_api_key(self, environ: Mapping[str, str] | None = None) -> str | None:
        """This account's own upstream key, or `None`. Never anyone else's.

        Read at call time, so a rotated key file or environment takes effect
        without a restart. A key file whose mode lets group or others read it
        is refused (raises), not silently used.
        """
        env = os.environ if environ is None else environ
        creds = self.credentials
        if creds.upstream_api_key_env:
            value = env.get(creds.upstream_api_key_env, "").strip()
            if value:
                return value
        if creds.upstream_api_key_file is not None:
            return read_key_file(creds.upstream_api_key_file)
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.account_id,
            "agents": sorted(self.agents),
            "credentials": self.credentials.to_dict(),
            "limits": self.limits.to_dict(),
        }


def read_key_file(path: Path) -> str | None:
    """Read a key file, refusing one that is not private to its owner (POSIX)."""
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    if os.name == "posix" and info.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise AccountError(
            f"key file {path} is readable by group or others; run `chmod 600 {path}`"
        )
    value = path.read_text(encoding="utf-8").strip()
    return value or None


def _normal(path: Path) -> str:
    """A path's identity for the uniqueness check: expanded, absolute, resolved if it exists."""
    expanded = Path(os.path.expanduser(str(path)))
    try:
        return str(expanded.resolve())
    except OSError:
        return str(expanded.absolute())


@dataclass(frozen=True)
class AccountBook:
    """Every account on this host, and which agent belongs to which."""

    accounts: tuple[Account, ...]
    source: Path | None = None

    def __post_init__(self) -> None:
        _check(self.accounts)

    def account_of(self, agent_id: str) -> Account | None:
        for account in self.accounts:
            if agent_id in account.agents:
                return account
        return None

    def require(self, agent_id: str) -> Account:
        """The agent's account, or `AccountError`: there is no default account to fall back to."""
        account = self.account_of(agent_id)
        if account is None:
            raise AccountError(
                f"agent {agent_id!r} belongs to no account, so it has no credential of its own; "
                "add it to an account in the accounts file (it is never given another account's)"
            )
        return account

    def get(self, account_id: str) -> Account:
        for account in self.accounts:
            if account.account_id == account_id:
                return account
        raise AccountError(f"no account named {account_id!r}")

    @property
    def agents(self) -> frozenset[str]:
        out: set[str] = set()
        for account in self.accounts:
            out |= account.agents
        return frozenset(out)

    def to_dict(self) -> dict[str, Any]:
        return {"version": 1, "accounts": [a.to_dict() for a in self.accounts]}

    # -- loading ---------------------------------------------------------

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> AccountBook:
        file = Path(path)
        try:
            data = yaml.safe_load(file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise AccountError(f"accounts file {file} does not exist") from None
        except yaml.YAMLError as exc:
            raise AccountError(f"accounts file {file} is not valid YAML: {exc}") from None
        return cls.from_dict(data, source=file)

    @classmethod
    def from_dict(cls, data: object, *, source: Path | None = None) -> AccountBook:
        where = f" in {source}" if source else ""
        if not isinstance(data, dict):
            raise AccountError(f"accounts file{where} must be a mapping with `accounts:`")
        version = data.get("version", 1)
        if version != 1:
            raise AccountError(f"accounts file{where} has version {version!r}; this build reads 1")
        unknown = set(data) - {"version", "accounts"}
        if unknown:
            raise AccountError(f"accounts file{where} has unknown keys: {sorted(unknown)}")
        raw = data.get("accounts")
        if not isinstance(raw, list) or not raw:
            raise AccountError(f"accounts file{where} must list at least one account")
        base = source.parent if source else Path.cwd()
        accounts = tuple(_parse_account(entry, i, base) for i, entry in enumerate(raw))
        return cls(accounts=accounts, source=source)

    @classmethod
    def find(cls, root: Path) -> AccountBook | None:
        """`causalmesh.accounts.yaml` in `root` or its parents, or `None`."""
        for directory in (root, *root.parents):
            candidate = directory / DEFAULT_FILENAME
            if candidate.is_file():
                return cls.load(candidate)
        return None


_ACCOUNT_KEYS = {"id", "agents", "credentials", "limits"}
_CREDENTIAL_KEYS = {
    "upstream_api_key_env",
    "upstream_api_key_file",
    "claude_config_dir",
    "home",
    "anthropic_api_key_env",
    "openai_api_key_env",
    "claims_token_env",
}
_LIMIT_KEYS = {"requests_per_day", "tokens_per_day", "usd_per_day"}


def _parse_account(entry: object, index: int, base: Path) -> Account:
    label = f"accounts[{index}]"
    if not isinstance(entry, dict):
        raise AccountError(f"{label} must be a mapping")
    unknown = set(entry) - _ACCOUNT_KEYS
    if unknown:
        raise AccountError(f"{label} has unknown keys: {sorted(unknown)}")
    account_id = entry.get("id")
    if not isinstance(account_id, str) or not ACCOUNT_ID.fullmatch(account_id):
        raise AccountError(
            f"{label}.id must be 1-64 letters, digits or . _ -, starting with a letter or digit"
        )
    label = f"account {account_id!r}"
    agents = entry.get("agents")
    if not isinstance(agents, list) or not agents:
        raise AccountError(f"{label} must list its agents under `agents:`")
    for agent in agents:
        if not isinstance(agent, str) or not agent.strip():
            raise AccountError(f"{label} names an agent that is not a non-empty string")
    if len(set(agents)) != len(agents):
        raise AccountError(f"{label} names the same agent twice")

    creds_raw = entry.get("credentials") or {}
    if not isinstance(creds_raw, dict):
        raise AccountError(f"{label}.credentials must be a mapping")
    unknown = set(creds_raw) - _CREDENTIAL_KEYS
    if unknown:
        raise AccountError(f"{label}.credentials has unknown keys: {sorted(unknown)}")
    kwargs: dict[str, Any] = {}
    for key, value in creds_raw.items():
        if not isinstance(value, str) or not value.strip():
            raise AccountError(f"{label}.credentials.{key} must be a non-empty string")
        if key.endswith("_env"):
            if not ENV_NAME.fullmatch(value):
                raise AccountError(
                    f"{label}.credentials.{key} must be an environment variable *name*, "
                    "never the key itself"
                )
            kwargs[key] = value
        else:
            path = Path(os.path.expanduser(value))
            kwargs[key] = path if path.is_absolute() else (base / path)
    credentials = AccountCredentials(**kwargs)

    limits_raw = entry.get("limits") or {}
    if not isinstance(limits_raw, dict):
        raise AccountError(f"{label}.limits must be a mapping")
    unknown = set(limits_raw) - _LIMIT_KEYS
    if unknown:
        raise AccountError(f"{label}.limits has unknown keys: {sorted(unknown)}")
    limit_kwargs: dict[str, Any] = {}
    for key in ("requests_per_day", "tokens_per_day"):
        if key in limits_raw:
            value = limits_raw[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise AccountError(f"{label}.limits.{key} must be a non-negative integer")
            limit_kwargs[key] = value
    if "usd_per_day" in limits_raw:
        value = limits_raw["usd_per_day"]
        if isinstance(value, float):
            raise AccountError(
                f'{label}.limits.usd_per_day must be quoted ("5.00") or an integer; '
                "money is never a float"
            )
        try:
            amount = Decimal(str(value))
        except InvalidOperation:
            raise AccountError(f"{label}.limits.usd_per_day is not a number") from None
        if not amount.is_finite() or amount < 0:
            raise AccountError(f"{label}.limits.usd_per_day must be a non-negative amount")
        limit_kwargs["usd_per_day"] = amount
    return Account(
        account_id=account_id,
        agents=frozenset(agents),
        credentials=credentials,
        limits=AccountLimits(**limit_kwargs),
    )


def _check(accounts: Iterable[Account]) -> None:
    """The three invariants in the module docstring, checked once, at load."""
    seen_ids: set[str] = set()
    owner_of_agent: dict[str, str] = {}
    owner_of_source: dict[tuple[str, str], str] = {}
    for account in accounts:
        if account.account_id in seen_ids:
            raise AccountError(f"two accounts are named {account.account_id!r}")
        seen_ids.add(account.account_id)
        for agent in sorted(account.agents):
            other = owner_of_agent.get(agent)
            if other is not None:
                raise AccountError(
                    f"agent {agent!r} is in accounts {other!r} and {account.account_id!r}; "
                    "an agent has exactly one account"
                )
            owner_of_agent[agent] = account.account_id
        for source in account.credentials.sources():
            other = owner_of_source.get(source)
            if other is not None and other != account.account_id:
                raise AccountError(
                    f"accounts {other!r} and {account.account_id!r} both use the {source[0]} "
                    f"{source[1]}; a credential belongs to one account, or one person's "
                    "login pays for another's agents"
                )
            owner_of_source[source] = account.account_id
