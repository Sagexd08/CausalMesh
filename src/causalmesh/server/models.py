from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel


class ExecuteRequest(BaseModel):
    agent_id: str
    arguments: dict[str, Any] = {}


class ToolMeta(BaseModel):
    name: str
    kind: str
    mutating: bool
    description: str


class ToolListResponse(BaseModel):
    tools: list[ToolMeta]


class CoverageTool(BaseModel):
    name: str
    kind: str
    declared_mutating: bool
    handler_behavior_verified: Literal[False]
    resource_scope_declared: bool
    resource_scope_mode: Literal["explicit", "legacy_path_fallback_possible"]


class CoverageResponse(BaseModel):
    """Authenticated snapshot of what this gateway process actually covers."""

    status: Literal["partial"]
    policy: dict[str, Any]
    identity: dict[str, Any]
    integration: dict[str, Any]
    evidence: dict[str, Any]
    known_uncovered: list[str]


class ExecuteResponse(BaseModel):
    allowed: bool
    executed: bool
    denied: bool
    failed: bool
    tool: str
    agent_id: str
    event_id: str | None
    recorded: bool
    reason: str
    rule: str
    audit_error: str | None
    would_refuse: bool
    # What the handler returned, when it ran and the value is JSON-encodable.
    # `value_omitted` says why it is absent otherwise. Additive: a client that
    # ignores both behaves as it did before.
    value: Any = None
    value_omitted: str | None = None
