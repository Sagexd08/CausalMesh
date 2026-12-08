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


__all__ = ["CHECKPOINT_DOMAIN", "MANDATE_DOMAIN", "sign_statement", "statement_bytes", "verify_statement"]
