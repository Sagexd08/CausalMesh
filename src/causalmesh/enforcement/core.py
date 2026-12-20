"""The enforcement layer: an ordered set of protocols, any of which can refuse a tool call.

The gate (`policy.gate`) answers one question about one resource. An agent's
tool call is wider than that: a `Bash` command can write five files, read
another person's login and open a socket in one line. The enforcement layer
takes the whole call, hands it to each protocol in turn, and refuses it if
any protocol refuses. A protocol may also abstain (return `None`) when the
call is outside what it governs.

Three protocols are built in, each named for what it holds:

- `account-boundary` (`protocols/account.py`): an agent acts only as its own
  account, and never reads, names or switches to another account's
  credentials.
- `execution-boundary` (`protocols/boundary.py`): writes stay inside the
  workspace root, protected files stay untouched, and shell commands are
  parsed for what they write, run and reach before they run.
- `contract` (`protocols/contract.py`): every write goes through the
  contract gate (ownership, contested paths, budgets) and the shared claim
  registry, so another session's live lease refuses it.

Every other protocol is added through `register_protocol`, or through the
`causalmesh.protocols` entry-point group of an installed package, and is
switched on by naming it in `enforcement.protocols` in `causalmesh.yaml`.
That registry is the one way in: a protocol is never loaded from a path in
the contract, because a contract names policy, not code (the same line
`serve --tools` draws).

Deny overrides. A refusal is returned as data (`Decision`), never raised,
and a protocol that raises is itself a refusal: an enforcement layer that
fails open on its own bug enforces nothing.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from causalmesh.accounts import AccountBook
    from causalmesh.claims import ClaimRegistry
    from causalmesh.claims.remote import RemoteClaimRegistry
    from causalmesh.enforcement.config import EnforcementConfig
    from causalmesh.policy import Contract

ENTRY_POINT_GROUP = "causalmesh.protocols"


@dataclass(frozen=True)
class ToolCall:
    """One tool call an agent is about to make, in harness-neutral terms."""

    agent_id: str
    tool: str
    cwd: Path
    account_id: str | None = None
    # Files the call writes, and files it reads, as the harness named them.
    writes: tuple[str, ...] = ()
    reads: tuple[str, ...] = ()
    # The shell command line, for a shell tool.
    command: str | None = None
    # Hosts the call reaches (a fetch tool's URL host).
    hosts: tuple[str, ...] = ()
    raw: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Decision:
    """A protocol's answer. `allowed=False` is a refusal; the reason says what to change."""

    allowed: bool
    protocol: str
    rule: str
    reason: str

    @property
    def refused(self) -> bool:
        return not self.allowed

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "protocol": self.protocol,
            "rule": self.rule,
            "reason": self.reason,
        }


@dataclass
class EnforcementContext:
    """What every protocol may consult. Built once per call."""

    root: Path
    config: EnforcementConfig
    contract: Contract | None = None
    accounts: AccountBook | None = None
    registry: ClaimRegistry | None = None
    remote_claims: RemoteClaimRegistry | None = None
    environ: Mapping[str, str] = field(default_factory=dict)
    clock_us: Callable[[], int] = field(default_factory=lambda: lambda: time.time_ns() // 1000)


@runtime_checkable
class EnforcementProtocol(Protocol):
    """Anything with a name that can look at a call and refuse it, allow it or abstain."""

    name: str

    def evaluate(self, call: ToolCall, context: EnforcementContext) -> Decision | None: ...


ProtocolFactory = Callable[[], EnforcementProtocol]

_REGISTRY: dict[str, ProtocolFactory] = {}
_BUILTINS_LOADED = False


def register_protocol(name: str, factory: ProtocolFactory, *, replace: bool = False) -> None:
    """Make a protocol available under `name`. It runs only where a contract names it."""
    if not name or not name.replace("-", "").replace("_", "").isalnum():
        raise ValueError(f"protocol name {name!r} must be letters, digits, - or _")
    if name in _REGISTRY and not replace:
        raise ValueError(f"a protocol named {name!r} is already registered")
    _REGISTRY[name] = factory


def _load_builtins() -> None:
    global _BUILTINS_LOADED
    if _BUILTINS_LOADED:
        return
    _BUILTINS_LOADED = True
    from causalmesh.enforcement.protocols.account import AccountBoundaryProtocol
    from causalmesh.enforcement.protocols.boundary import ExecutionBoundaryProtocol
    from causalmesh.enforcement.protocols.contract import ContractProtocol

    for factory in (AccountBoundaryProtocol, ExecutionBoundaryProtocol, ContractProtocol):
        _REGISTRY.setdefault(factory.name, factory)


def _load_entry_points(names: Iterable[str]) -> None:
    """Import only the named third-party protocols, never every installed one."""
    wanted = set(names) - set(_REGISTRY)
    if not wanted:
        return
    for entry in metadata.entry_points(group=ENTRY_POINT_GROUP):
        if entry.name in wanted:
            factory = entry.load()
            register_protocol(entry.name, factory)


def available_protocols() -> list[str]:
    _load_builtins()
    names = set(_REGISTRY)
    names |= {e.name for e in metadata.entry_points(group=ENTRY_POINT_GROUP)}
    return sorted(names)


BUILTIN_ORDER = ("account-boundary", "execution-boundary", "contract")


class EnforcementLayer:
    """Ordered protocols; the first refusal is the answer."""

    def __init__(self, protocols: Iterable[EnforcementProtocol]) -> None:
        self.protocols = tuple(protocols)

    @classmethod
    def from_names(cls, names: Iterable[str]) -> EnforcementLayer:
        names = tuple(names)
        _load_builtins()
        _load_entry_points(names)
        missing = [n for n in names if n not in _REGISTRY]
        if missing:
            raise ValueError(
                f"unknown enforcement protocol(s): {missing}; available: {available_protocols()}"
            )
        return cls(_REGISTRY[n]() for n in names)

    def evaluate(self, call: ToolCall, context: EnforcementContext) -> Decision:
        for protocol in self.protocols:
            try:
                decision = protocol.evaluate(call, context)
            except Exception as exc:  # noqa: BLE001 - a broken protocol refuses, never fails open
                return Decision(
                    allowed=False,
                    protocol=protocol.name,
                    rule="protocol-error",
                    reason=f"protocol {protocol.name!r} failed ({type(exc).__name__}: {exc}); "
                    "refusing rather than letting the call through unchecked",
                )
            if decision is not None and decision.refused:
                return decision
        return Decision(
            allowed=True,
            protocol="enforcement",
            rule="default-allow",
            reason=f"no protocol refuses this ({', '.join(p.name for p in self.protocols)})",
        )
