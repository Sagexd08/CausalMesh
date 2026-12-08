"""Domain-separated Ed25519 attestations for authority-bearing statements."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from causalmesh.events.canonical import canonical_json

from .keys import KeyPair, verify_signature

MANDATE_DOMAIN = b"causalmesh/task-mandate/v1"
CHECKPOINT_DOMAIN = b"causalmesh/checkpoint-review/v1"


def statement_bytes(domain: bytes, statement: Mapping[str, Any]) -> bytes:
    if not domain or b"\0" in domain:
        raise ValueError("attestation domain must be non-empty and contain no NUL")
    return domain + b"\0" + canonical_json(dict(statement)).encode("utf-8")


def sign_statement(keypair: KeyPair, domain: bytes, statement: Mapping[str, Any]) -> str:
    return keypair.sign(statement_bytes(domain, statement))


def verify_statement(
    public_key_hex: str, signature_hex: str, domain: bytes, statement: Mapping[str, Any]
) -> bool:
    return verify_signature(public_key_hex, signature_hex, statement_bytes(domain, statement))


def checkpoint_statement(
    *,
    agent_id: str,
    task_id: str,
    run_id: str,
    principal_id: str | None,
    mandate_id: str | None,
    tool: str,
    decision_id: str,
    timestamp_us: int,
    checkpoint: Mapping[str, Any],
    resource: Mapping[str, Any],
    approved: bool,
    reason: str,
) -> dict[str, Any]:
    """Canonical action context a reviewer signs and the offline verifier rebuilds."""
    return {
        "agent_id": agent_id,
        "approved": approved,
        "checkpoint": dict(checkpoint),
        "decision_id": decision_id,
        "mandate_id": mandate_id,
        "principal_id": principal_id,
        "reason": reason,
        "resource": dict(resource),
        "run_id": run_id,
        "task_id": task_id,
        "timestamp_us": timestamp_us,
        "tool": tool,
    }


__all__ = [
    "CHECKPOINT_DOMAIN",
    "MANDATE_DOMAIN",
    "checkpoint_statement",
    "sign_statement",
    "statement_bytes",
    "verify_statement",
]
