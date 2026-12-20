"""The contract: `causalmesh.yaml`, parsed and validated.

**What it is for.** AGENTS.md says what agents *should* do; it is read by
every major agent and enforced by none. This file says what they *may* do,
and the gate holds them to it. The two are siblings on purpose — a convention
every agent reads and no agent is held to is a convention without a
substrate, and this is the substrate half.

**Declared, never inferred.** Ownership, allowlists and budgets are written
by a person and read by the gate. Nothing here is learned from what agents
did, because a rule derived from behaviour cannot refuse that behaviour.

**Validation is strict, and says what to fix.** An unknown key is an error
rather than a shrug: a typo in `budgets` that silently parses as nothing is a
budget that does not exist, and a budget that does not exist reports a
confident zero. That is the same defect class recorded in `docs/backlog.md`,
so it fails loudly here.

**Absent means unrestricted; present means enforced.** A role with no
allowlist may reach anywhere; a role with an empty one may reach nowhere. The
distinction is deliberate and is what makes incremental adoption possible —
you declare the parts you care about and the rest keeps working.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from causalmesh.policy.resource import Resource, ResourceKind, path_match_key

__all__ = ["Checkpoint", "Contract", "ContractError", "Role", "parse_sdk_sections"]

CONTRACT_FILENAME = "causalmesh.yaml"

# `agent` and `tools` are the developer-SDK sections. The gate reads neither,
# but every command that reads a contract must accept the same file, so the
# core schema names them and validates their shape (`parse_sdk_sections`); a
# typo in any *other* top-level key is still an error.
_SDK_SECTIONS = {"agent", "tools"}
_TOP_LEVEL = {"version", "identity", "roles", "policy", "evidence", "enforcement"} | _SDK_SECTIONS
# The enforcement layer's own section (`causalmesh.enforcement.config` reads
# and validates it in full); the contract only checks the top-level shape.
_ENFORCEMENT_KEYS = {"protocols", "boundary", "claims"}
_AGENT_KEYS = {"id"}
_TOOL_ENTRY_KEYS = {"mode"}
_ALLOWED_TOOL_MODES = {"auto"}
_ROLE_KEYS = {"agent_id", "archetype", "owns", "allow", "budget"}
_BUDGET_KEYS = {"usd_total", "usd_per_call", "tokens", "wall_clock_s", "coordination_bytes"}
_POLICY_KEYS = {"arm", "contested", "budgets", "checkpoints"}
_EVIDENCE_KEYS = {"sign", "verify_on_exit"}
_IDENTITY_KEYS = {"keys"}
_CHECKPOINT_KEYS = {"on", "when", "require"}

SUPPORTED_VERSION = 1


class ContractError(ValueError):
    """The contract could not be read, or says something invalid."""


@dataclass(frozen=True, slots=True)
class Checkpoint:
    """One `policy.checkpoints` rule: when it fires, and what it requires.

    Shape matches `docs/FRAMEWORK-PLAN.md`'s proposed contract
    (`when: {usd: ">0.50"}`, `require: human`), with one difference: `on`
    names a `ResourceKind` value (`path`, `spend`, `endpoint`, `budget`) —
    that document's illustrative `on: payment` was prose, not the enum; the
    real key is `on: spend`.
    """

    on: str
    require: str
    when: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"on": self.on, "require": self.require, "when": dict(self.when)}


@dataclass(frozen=True, slots=True)
class Role:
    """One agent, and what it is permitted."""

    agent_id: str
    archetype: str = ""
    owns: tuple[str, ...] = ()
    allow: frozenset[str] | None = None
    budget: dict[str, Decimal] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "allow": sorted(self.allow) if self.allow is not None else None,
            "archetype": self.archetype,
            "budget": {key: f"{value:f}" for key, value in sorted(self.budget.items())},
            "owns": list(self.owns),
        }


@dataclass(frozen=True, slots=True)
class Contract:
    """A whole `causalmesh.yaml`, validated."""

    version: int = SUPPORTED_VERSION
    roles: tuple[Role, ...] = ()
    arm: str = "C3"
    contested: dict[str, str] = field(default_factory=dict)
    budgets: dict[str, Decimal] = field(default_factory=dict)
    sign: bool = True
    verify_on_exit: bool = True
    identity_keys_dir: Path | None = None
    checkpoints: tuple[Checkpoint, ...] = ()
    source: Path | None = None
    enforcement: dict[str, Any] = field(default_factory=dict)

    def role(self, agent_id: str) -> Role | None:
        return next((role for role in self.roles if role.agent_id == agent_id), None)

    def owner_of(self, path: str) -> str | None:
        """Which agent owns this path, if any.

        Longest declaration wins, so a specific file overrides the directory
        containing it. Without that, declaring `src/` and then carving out
        `src/config.py` for another agent would be impossible to express —
        and carving out one contested file is the common case.
        """
        normalized = self._path_key(path)
        best: tuple[int, str] | None = None
        for role in self.roles:
            for owned in role.owns:
                owned_name = path_match_key(owned)
                if _covers(owned_name, normalized) and (best is None or len(owned_name) > best[0]):
                    best = (len(owned_name), role.agent_id)
        return str(best[1]) if best else None

    def _path_key(self, path: str) -> str:
        """The key a path is compared under, relative to this contract's directory.

        Declarations are relative to the directory holding `causalmesh.yaml`.
        An absolute spelling of a file inside it (`/repo/forbidden/x`) is the
        same file as `forbidden/x` and must be decided as that file, or naming
        it absolutely walks around every declaration. An absolute path outside
        the directory is not something this contract speaks for.
        """
        key = path_match_key(path)
        if self.source is None:
            return key
        root = path_match_key(str(self.source.resolve().parent))
        prefix = root if root.endswith("/") else f"{root}/"
        if key.startswith(prefix):
            return key[len(prefix) :] or "."
        return key

    def allowlist_for(self, agent_id: str) -> set[str] | None:
        """Hosts this agent may reach, or None for unrestricted."""
        role = self.role(agent_id)
        if role is None or role.allow is None:
            return None
        return set(role.allow)

    def per_call_ceiling(self, agent_id: str) -> Decimal | None:
        role = self.role(agent_id)
        if role is None:
            return None
        return role.budget.get("usd_per_call")

    def budget_for(self, agent_id: str, resource: Resource) -> Decimal | None:
        """The total allowance covering this resource, if one is declared.

        A role's own budget takes precedence over the run-wide one: the
        specific statement should win over the general, the same way the
        longest path declaration wins in `owner_of`.
        """
        key = _budget_key(resource)
        if key is None:
            return None
        role = self.role(agent_id)
        if role is not None and key in role.budget:
            return role.budget[key]
        return self.budgets.get(key)

    def is_contested(self, path: str) -> bool:
        """Whether this path is declared as needing an exclusive lease."""
        normalized = self._path_key(path)
        return any(_covers(path_match_key(declared), normalized) for declared in self.contested)

    def to_dict(self) -> dict[str, Any]:
        out = self._core_dict()
        if self.enforcement:
            # Only when declared, so a contract without one keeps its shape.
            out["enforcement"] = self.enforcement
        return out

    def _core_dict(self) -> dict[str, Any]:
        return {
            "arm": self.arm,
            "budgets": {key: f"{value:f}" for key, value in sorted(self.budgets.items())},
            "checkpoints": [checkpoint.to_dict() for checkpoint in self.checkpoints],
            "contested": dict(sorted(self.contested.items())),
            "identity_keys_dir": str(self.identity_keys_dir) if self.identity_keys_dir else None,
            "roles": [role.to_dict() for role in self.roles],
            "sign": self.sign,
            "verify_on_exit": self.verify_on_exit,
            "version": self.version,
        }

    @classmethod
    def load(cls, path: Path | str) -> Contract:
        """Read and validate a contract file."""
        path = Path(path)
        if not path.is_file():
            raise ContractError(f"no contract at {path}")
        try:
            import yaml
        except ImportError as exc:
            raise ContractError("pyyaml is required to read a contract") from exc
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise ContractError(f"{path} is not valid YAML: {exc}") from exc
        if raw is None:
            raise ContractError(f"{path} is empty")
        return cls.from_dict(raw, source=path)

    @classmethod
    def find(cls, start: Path | str | None = None) -> Contract | None:
        """Walk upward for a contract, returning None if there is none.

        None rather than raising, because running without a contract is a
        normal state — it is what every user has before they adopt this.
        """
        current = Path(start or Path.cwd()).resolve()
        for candidate in (current, *current.parents):
            found = candidate / CONTRACT_FILENAME
            if found.is_file():
                return cls.load(found)
        return None

    @classmethod
    def from_dict(cls, raw: Any, *, source: Path | None = None) -> Contract:
        if not isinstance(raw, dict):
            raise ContractError("a contract must be a mapping at the top level")
        _reject_unknown(raw, _TOP_LEVEL, "top level")
        # The gate does not use these; they are checked here so that a bad
        # `agent:`/`tools:` section fails every command the same way.
        parse_sdk_sections(raw)

        version = raw.get("version", SUPPORTED_VERSION)
        if version != SUPPORTED_VERSION:
            raise ContractError(
                f"contract version {version!r} is not supported; this build reads "
                f"version {SUPPORTED_VERSION}"
            )

        policy = raw.get("policy") or {}
        if not isinstance(policy, dict):
            raise ContractError("`policy` must be a mapping")
        _reject_unknown(policy, _POLICY_KEYS, "policy")

        arm = str(policy.get("arm", "C3")).upper()
        if arm not in {"C0", "C1", "C2", "C3"}:
            raise ContractError(f"unknown arm {arm!r}; expected one of C0, C1, C2, C3")

        contested = policy.get("contested") or {}
        if not isinstance(contested, dict):
            raise ContractError("`policy.contested` must be a mapping of path to mode")

        evidence = raw.get("evidence") or {}
        if not isinstance(evidence, dict):
            raise ContractError("`evidence` must be a mapping")
        _reject_unknown(evidence, _EVIDENCE_KEYS, "evidence")

        identity = raw.get("identity") or {}
        if not isinstance(identity, dict):
            raise ContractError("`identity` must be a mapping")
        _reject_unknown(identity, _IDENTITY_KEYS, "identity")
        identity_keys = identity.get("keys")
        identity_keys_dir = Path(identity_keys) if identity_keys else None

        enforcement = raw.get("enforcement") or {}
        if not isinstance(enforcement, dict):
            raise ContractError("`enforcement` must be a mapping")
        _reject_unknown(enforcement, _ENFORCEMENT_KEYS, "enforcement")

        checkpoints = tuple(
            _parse_checkpoint(entry, index)
            for index, entry in enumerate(policy.get("checkpoints") or [])
        )

        roles = tuple(
            _parse_role(entry, index) for index, entry in enumerate(raw.get("roles") or [])
        )
        seen: set[str] = set()
        for role in roles:
            if role.agent_id in seen:
                raise ContractError(f"duplicate agent_id {role.agent_id!r} in roles")
            seen.add(role.agent_id)

        return cls(
            arm=arm,
            budgets=_parse_budget(policy.get("budgets") or {}, "policy.budgets"),
            checkpoints=checkpoints,
            contested={str(key): str(value) for key, value in contested.items()},
            enforcement=dict(enforcement),
            identity_keys_dir=identity_keys_dir,
            roles=roles,
            sign=bool(evidence.get("sign", True)),
            source=source,
            verify_on_exit=bool(evidence.get("verify_on_exit", True)),
            version=int(version),
        )


def parse_sdk_sections(raw: dict[str, Any]) -> tuple[str | None, tuple[str, ...]]:
    """Validate the SDK-only `agent` and `tools` sections of a contract mapping.

    Returns `(default agent id or None, declared tool names)`. The contract
    itself ignores both; `causalmesh.sdk.config` uses the result. This is the
    one implementation, so `policy validate`, `policy show`, `policy check`,
    `serve` and `CausalMesh.from_config` cannot disagree about a file.
    """
    agent_section = raw.get("agent")
    agent_id: str | None = None
    if agent_section is not None:
        if not isinstance(agent_section, dict):
            raise ContractError("`agent` must be a mapping")
        _reject_unknown(agent_section, _AGENT_KEYS, "`agent`")
        raw_id = agent_section.get("id")
        if raw_id is not None:
            if not isinstance(raw_id, str) or not raw_id.strip():
                raise ContractError("`agent.id` must be a non-empty string")
            agent_id = raw_id.strip()

    tools_section = raw.get("tools")
    names: list[str] = []
    if tools_section is not None:
        if not isinstance(tools_section, dict):
            raise ContractError("`tools` must be a mapping")
        for tool_name, tool_conf in tools_section.items():
            if not isinstance(tool_name, str) or not tool_name.strip():
                raise ContractError("`tools` keys must be non-empty strings")
            if tool_conf is not None:
                if not isinstance(tool_conf, dict):
                    raise ContractError(f"`tools.{tool_name}` must be a mapping or null")
                _reject_unknown(tool_conf, _TOOL_ENTRY_KEYS, f"`tools.{tool_name}`")
                mode = tool_conf.get("mode", "auto")
                if mode not in _ALLOWED_TOOL_MODES:
                    raise ContractError(
                        f"`tools.{tool_name}.mode` must be one of "
                        f"{sorted(_ALLOWED_TOOL_MODES)}, got {mode!r}"
                    )
            names.append(tool_name.strip())
    return agent_id, tuple(names)


def _parse_role(entry: Any, index: int) -> Role:
    where = f"roles[{index}]"
    if not isinstance(entry, dict):
        raise ContractError(f"{where} must be a mapping")
    _reject_unknown(entry, _ROLE_KEYS, where)

    agent_id = entry.get("agent_id")
    if not isinstance(agent_id, str) or not agent_id.strip():
        raise ContractError(f"{where} needs a non-empty `agent_id`")

    owns = entry.get("owns") or []
    if not isinstance(owns, list) or not all(isinstance(item, str) for item in owns):
        raise ContractError(f"{where}.owns must be a list of paths")

    allow = entry.get("allow")
    if allow is not None:
        if not isinstance(allow, list) or not all(isinstance(item, str) for item in allow):
            raise ContractError(f"{where}.allow must be a list of hosts")
        allow = frozenset(item.strip().lower() for item in allow)

    return Role(
        agent_id=agent_id.strip(),
        allow=allow,
        archetype=str(entry.get("archetype") or ""),
        budget=_parse_budget(entry.get("budget") or {}, f"{where}.budget"),
        owns=tuple(owns),
    )


def _parse_checkpoint(entry: Any, index: int) -> Checkpoint:
    where = f"policy.checkpoints[{index}]"
    if not isinstance(entry, dict):
        raise ContractError(f"{where} must be a mapping")
    # YAML 1.1 reads an unquoted `on` as the boolean True, so `on: path`
    # written the obvious way arrived here as {True: "path"} and failed with
    # a TypeError instead of loading. `on` is the documented key; accept it.
    entry = {"on" if key is True else key: value for key, value in entry.items()}
    _reject_unknown(entry, _CHECKPOINT_KEYS, where)

    on = entry.get("on")
    if not isinstance(on, str) or not on.strip():
        raise ContractError(f"{where} needs a non-empty `on`")

    require = entry.get("require", "human")
    if not isinstance(require, str) or not require.strip():
        raise ContractError(f"{where}.require must be a non-empty string")

    when = entry.get("when") or {}
    if not isinstance(when, dict):
        raise ContractError(f"{where}.when must be a mapping")

    return Checkpoint(
        on=on.strip(),
        require=require.strip(),
        when={str(key): str(value) for key, value in when.items()},
    )


def _parse_budget(raw: Any, where: str) -> dict[str, Decimal]:
    if not isinstance(raw, dict):
        raise ContractError(f"{where} must be a mapping")
    _reject_unknown(raw, _BUDGET_KEYS, where)
    parsed: dict[str, Decimal] = {}
    for key, value in raw.items():
        if isinstance(value, float):
            raise ContractError(
                f"{where}.{key} must be quoted or an integer, not a float "
                f"({value!r} cannot be represented exactly)"
            )
        try:
            parsed[str(key)] = Decimal(str(value))
        except (InvalidOperation, TypeError) as exc:
            raise ContractError(f"{where}.{key} is not a number: {value!r}") from exc
        if parsed[str(key)] < 0:
            raise ContractError(f"{where}.{key} must not be negative")
    return parsed


def _reject_unknown(mapping: dict[str, Any], known: set[str], where: str) -> None:
    """Fail on a key this version does not understand.

    Named neighbours in the message, because the usual cause is a typo or a
    key from a newer version, and both are fixed by seeing the valid set.
    """
    unknown = set(mapping) - known
    if unknown:
        raise ContractError(
            f"unknown key(s) in {where}: {', '.join(sorted(map(str, unknown)))}. "
            f"Valid keys here: {', '.join(sorted(known))}"
        )


def _budget_key(resource: Resource) -> str | None:
    """Which declared budget governs this resource."""
    if resource.kind is ResourceKind.SPEND:
        return "usd_total"
    if resource.kind is ResourceKind.BUDGET:
        name: str = resource.to_dict()["name"]
        return name
    return None


def _covers(declaration: str, candidate: str) -> bool:
    """Whether a declared path covers a candidate path.

    Exact match, or the declaration is a directory prefix of the candidate.
    Compared on segment boundaries so `src/app` does not cover
    `src/application.py` — a prefix test without this is how an ownership
    rule silently claims a neighbour's file.
    """
    if declaration == candidate:
        return True
    prefix = declaration if declaration.endswith("/") else f"{declaration}/"
    return candidate.startswith(prefix)
