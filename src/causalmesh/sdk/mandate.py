"""A task-scoped authority envelope for SDK-managed tool calls."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from causalmesh.crypto.attestation import MANDATE_DOMAIN, sign_statement, verify_statement
from causalmesh.crypto.keys import KeyPair
from causalmesh.policy.resource import Resource, path_match_key

if TYPE_CHECKING:
    from causalmesh.hooks.lifecycle import GateDecision

_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


@dataclass(frozen=True, slots=True)
class TaskMandate:
    """A principal-signed task scope evaluated before a tool handler runs.

    ``expires_at_us`` uses the SDK session's logical clock. A path declaration
    covers itself and descendants on segment boundaries. The issuer public key
    is supplied separately by the trusted host; a key carried by this object is
    never treated as its own trust anchor.
    """

    mandate_id: str
    allowed_tools: frozenset[str]
    allowed_paths: tuple[str, ...]
    expires_at_us: int
    principal_id: str
    task_id: str
    signature: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.mandate_id, str) or not _IDENTIFIER.fullmatch(self.mandate_id):
            raise ValueError(f"mandate_id must be a valid identifier, got {self.mandate_id!r}")
        for field, value in (("principal_id", self.principal_id), ("task_id", self.task_id)):
            if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
                raise ValueError(f"{field} must be a valid identifier, got {value!r}")
        if isinstance(self.allowed_tools, (str, bytes)):
            raise ValueError("allowed_tools must be a collection of tool identifiers")
        if isinstance(self.allowed_paths, str):
            raise ValueError("allowed_paths must be a collection of paths")
        tools = frozenset(self.allowed_tools)
        if not tools or any(
            not isinstance(tool, str) or not _IDENTIFIER.fullmatch(tool) for tool in tools
        ):
            raise ValueError("allowed_tools must contain valid tool identifiers")
        if isinstance(self.expires_at_us, bool) or not isinstance(self.expires_at_us, int):
            raise ValueError("expires_at_us must be an integer logical timestamp")
        if self.expires_at_us < 0:
            raise ValueError("expires_at_us must be non-negative")
        if any(not isinstance(path, str) for path in self.allowed_paths):
            raise ValueError("allowed_paths must contain strings")
        normalized = tuple(sorted({Resource.path(path).name for path in self.allowed_paths}))
        if not normalized:
            raise ValueError("allowed_paths must contain at least one path")
        if self.signature is not None and (
            not isinstance(self.signature, str)
            or not re.fullmatch(r"[0-9a-f]{128}", self.signature)
        ):
            raise ValueError("signature must be a 64-byte lowercase hexadecimal Ed25519 signature")
        object.__setattr__(self, "allowed_paths", normalized)
        object.__setattr__(self, "allowed_tools", tools)

    @classmethod
    def issue(
        cls,
        *,
        signing_key: KeyPair,
        mandate_id: str,
        task_id: str,
        allowed_tools: frozenset[str],
        allowed_paths: tuple[str, ...],
        expires_at_us: int,
    ) -> TaskMandate:
        """Create a mandate signed by its authorizing principal key."""
        unsigned = cls(
            mandate_id=mandate_id,
            allowed_tools=allowed_tools,
            allowed_paths=allowed_paths,
            expires_at_us=expires_at_us,
            principal_id=signing_key.actor_id,
            task_id=task_id,
        )
        return cls(
            mandate_id=unsigned.mandate_id,
            allowed_tools=unsigned.allowed_tools,
            allowed_paths=unsigned.allowed_paths,
            expires_at_us=unsigned.expires_at_us,
            principal_id=unsigned.principal_id,
            task_id=unsigned.task_id,
            signature=sign_statement(signing_key, MANDATE_DOMAIN, unsigned.signing_payload()),
        )

    def signing_payload(self) -> dict[str, object]:
        return {
            "allowed_paths": list(self.allowed_paths),
            "allowed_tools": sorted(self.allowed_tools),
            "expires_at_us": self.expires_at_us,
            "mandate_id": self.mandate_id,
            "principal_id": self.principal_id,
            "task_id": self.task_id,
        }

    def verify(self, public_key_hex: str) -> bool:
        return self.signature is not None and verify_statement(
            public_key_hex, self.signature, MANDATE_DOMAIN, self.signing_payload()
        )

    def to_dict(self) -> dict[str, object]:
        return {**self.signing_payload(), "signature": self.signature}

    @classmethod
    def from_dict(cls, value: Mapping[str, object]) -> TaskMandate:
        """Load the exact JSON shape emitted by :meth:`to_dict`."""
        fields = {
            "mandate_id",
            "allowed_tools",
            "allowed_paths",
            "expires_at_us",
            "principal_id",
            "task_id",
            "signature",
        }
        if not isinstance(value, Mapping) or set(value) != fields:
            raise ValueError(
                f"mandate must contain exactly these fields: {', '.join(sorted(fields))}"
            )
        tools, paths = value["allowed_tools"], value["allowed_paths"]
        if (
            not isinstance(tools, list)
            or not all(isinstance(tool, str) for tool in tools)
            or not isinstance(paths, list)
            or not all(isinstance(path, str) for path in paths)
        ):
            raise ValueError("allowed_tools and allowed_paths must be arrays of strings")
        mandate_id = value["mandate_id"]
        principal_id = value["principal_id"]
        task_id = value["task_id"]
        expires_at_us = value["expires_at_us"]
        if (
            not isinstance(mandate_id, str)
            or not isinstance(principal_id, str)
            or not isinstance(task_id, str)
        ):
            raise ValueError("mandate_id, principal_id and task_id must be strings")
        if isinstance(expires_at_us, bool) or not isinstance(expires_at_us, int):
            raise ValueError("expires_at_us must be an integer logical timestamp")
        signature = value["signature"]
        if signature is not None and not isinstance(signature, str):
            raise ValueError("signature must be a string or null")
        return cls(
            mandate_id=mandate_id,
            allowed_tools=frozenset(tools),
            allowed_paths=tuple(paths),
            expires_at_us=expires_at_us,
            principal_id=principal_id,
            task_id=task_id,
            signature=signature,
        )

    def refusal(
        self,
        *,
        tool: str,
        resources: tuple[Resource, ...],
        now_us: int,
        path_key: Callable[[str], str] | None = None,
    ) -> GateDecision | None:
        """Return a pre-action refusal, or ``None`` when this mandate permits the call."""
        from causalmesh.hooks.lifecycle import GateDecision

        if now_us >= self.expires_at_us:
            return GateDecision(False, "task mandate has expired", rule="mandate_expired")
        if tool not in self.allowed_tools:
            return GateDecision(
                False, f"tool {tool!r} is outside the task mandate", rule="mandate_tool"
            )
        if any(resource.kind.value != "path" for resource in resources):
            return GateDecision(
                False,
                "task mandate path scope cannot authorize a non-path resource",
                rule="mandate_resource",
            )
        if not resources or any(
            not any(_covers(allowed, resource.name, path_key) for allowed in self.allowed_paths)
            for resource in resources
        ):
            return GateDecision(
                False,
                "resource is outside the task mandate or was not declared by the tool",
                rule="mandate_resource",
            )
        return None


def _covers(declaration: str, candidate: str, path_key: Callable[[str], str] | None) -> bool:
    key = path_key or path_match_key
    declaration_key = key(declaration)
    candidate_key = key(candidate)
    return candidate_key == declaration_key or candidate_key.startswith(
        declaration_key.rstrip("/") + "/"
    )


__all__ = ["TaskMandate"]
