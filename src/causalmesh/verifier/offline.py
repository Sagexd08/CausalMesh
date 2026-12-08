"""The offline chain verifier (spec §26).

Takes a log, a public key ring and optional anchors — and nothing else. No
relay, no database, no network. That constraint is the whole point: evidence
that can only be checked by the system that produced it is not evidence, and
§82 requires verification to succeed on another machine from an export alone.

The verifier is deliberately *total*: it never raises on a malformed log. A
tampered log is entitled to contain garbage, and a verifier that crashes on
the first corrupt record cannot report how much of the log survived. Every
problem becomes a located `VerificationFailure` instead.

It re-derives everything it checks. Nothing recorded in the log is trusted:
digests are recomputed from canonical bytes, signatures are checked against
the key ring rather than against the public key the record carries, and
sequence ordering is validated independently of any claim the log makes about
itself.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..crypto.attestation import (
    CHECKPOINT_DOMAIN,
    MANDATE_DOMAIN,
    checkpoint_statement,
    verify_statement,
)
from ..crypto.chain import GENESIS_HASH, ChainedEvent, compute_chain_hash
from ..crypto.keys import PublicKeyRing, verify_signature
from ..events.canonical import path_match_key
from ..events.schema import SCHEMA_VERSION, Event, EventIdentity, EventType
from .result import AnchorStatus, FailureKind, VerificationFailure, VerificationResult

__all__ = [
    "SUPPORTED_SCHEMA_VERSIONS",
    "load_chain",
    "parse_record",
    "verify_chain",
]


SUPPORTED_SCHEMA_VERSIONS = frozenset({SCHEMA_VERSION})

_REQUIRED_RECORD_FIELDS = frozenset(
    {"actor_public_key", "chain_hash", "event", "previous_hash", "signature"}
)


def parse_record(record: dict[str, Any]) -> ChainedEvent:
    """Rebuild a `ChainedEvent` from its persisted form.

    Raises `ValueError` on anything structurally unusable; `verify_chain`
    catches that and records it as a `MALFORMED_RECORD` failure rather than
    letting it escape.
    """
    if not isinstance(record, dict):
        raise ValueError(f"record must be an object, got {type(record).__name__}")

    missing = _REQUIRED_RECORD_FIELDS - set(record)
    if missing:
        raise ValueError(f"record is missing required fields: {sorted(missing)}")

    payload = record["event"]
    if not isinstance(payload, dict):
        raise ValueError(f"event must be an object, got {type(payload).__name__}")

    identity_data = payload.get("identity")
    if not isinstance(identity_data, dict):
        raise ValueError("event.identity must be an object")

    try:
        identity = EventIdentity(
            experiment_id=identity_data["experiment_id"],
            task_id=identity_data["task_id"],
            run_id=identity_data["run_id"],
            agent_id=identity_data["agent_id"],
            arm=identity_data["arm"],
        )
        event = Event(
            event_id=payload["event_id"],
            identity=identity,
            event_type=EventType(payload["event_type"]),
            sequence=payload["sequence"],
            timestamp_us=payload["timestamp_us"],
            paths=tuple(payload.get("paths", ())),
            references=tuple(payload.get("references", ())),
            parent_id=payload.get("parent_id"),
            payload=payload.get("payload", {}),
            schema_version=payload.get("schema_version", SCHEMA_VERSION),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"event could not be reconstructed: {exc}") from exc

    for name in ("actor_public_key", "chain_hash", "previous_hash", "signature"):
        if not isinstance(record[name], str):
            raise ValueError(f"{name} must be a string")

    return ChainedEvent(
        event=event,
        previous_hash=record["previous_hash"],
        chain_hash=record["chain_hash"],
        signature=record["signature"],
        actor_public_key=record["actor_public_key"],
    )


def load_chain(path: Path) -> list[dict[str, Any]]:
    """Read a JSONL chain file into raw records.

    Records are returned undecoded so that `verify_chain` can report a
    malformed line at its real index instead of failing the whole load.
    """
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                records.append(json.loads(stripped))
            except json.JSONDecodeError:
                records.append({"__unparseable__": stripped[:200]})
    return records


def _verify_anchors(
    chain: list[ChainedEvent],
    anchors: dict[int, str] | None,
) -> tuple[AnchorStatus, int, list[VerificationFailure]]:
    """Check external chain-head anchors and compute suffix exposure (§28).

    An anchor pins the chain head at some sequence to an externally recorded
    digest. It is what closes the suffix-truncation gap: events after the
    highest matching anchor are unprotected, and that count is reported rather
    than glossed over.
    """
    if not anchors:
        return AnchorStatus.NOT_ANCHORED, len(chain), []

    by_sequence = {link.event.sequence: (index, link) for index, link in enumerate(chain)}
    failures: list[VerificationFailure] = []
    matched: list[int] = []

    for sequence in sorted(anchors):
        expected = anchors[sequence]
        found = by_sequence.get(sequence)
        if found is None:
            failures.append(
                VerificationFailure(
                    kind=FailureKind.ANCHOR_MISSING_EVENT,
                    index=-1,
                    sequence=sequence,
                    detail=(
                        f"anchor pins sequence {sequence} to {expected[:16]}... "
                        "but the log contains no such event"
                    ),
                )
            )
            continue

        index, link = found
        if link.chain_hash != expected:
            failures.append(
                VerificationFailure(
                    kind=FailureKind.ANCHOR_MISMATCH,
                    index=index,
                    sequence=sequence,
                    event_id=link.event.event_id,
                    detail=(
                        f"anchor expects {expected[:16]}... at sequence {sequence}, "
                        f"log has {link.chain_hash[:16]}..."
                    ),
                )
            )
            continue
        matched.append(sequence)

    if failures:
        return AnchorStatus.MISMATCH, len(chain), failures

    highest = max(matched)
    unanchored = sum(1 for link in chain if link.event.sequence > highest)
    return AnchorStatus.VERIFIED, unanchored, []


def verify_chain(
    records: list[dict[str, Any]],
    key_ring: PublicKeyRing,
    anchors: dict[int, str] | None = None,
    *,
    genesis: str = GENESIS_HASH,
) -> VerificationResult:
    """Verify a chain from records, keys and optional anchors.

    Checks applied to every link, in order:

    1. the record parses into a well-formed event;
    2. its schema version is one this verifier understands;
    3. its recomputed digest matches the recorded `chain_hash`;
    4. it links to its predecessor (the first must link to genesis);
    5. its sequence increases by exactly one from the previous link;
    6. its actor is known to the key ring, and the key the record carries
       matches the ring's key for that actor;
    7. its signature verifies over the chain digest;
    8. its event id has not been seen before in this log.

    Check 6 is what makes attribution meaningful. Verifying against the key
    embedded in the record would be circular — an attacker who re-signs an
    event with their own key would also replace that field, and the log would
    verify perfectly while crediting the wrong actor.
    """
    failures: list[VerificationFailure] = []
    chain: list[ChainedEvent] = []
    seen_event_ids: dict[str, int] = {}
    schema_versions: set[int] = set()
    actors: set[str] = set()

    previous_hash = genesis
    expected_sequence: int | None = None

    for index, record in enumerate(records):
        try:
            link = parse_record(record)
        except (ValueError, TypeError) as exc:
            failures.append(
                VerificationFailure(kind=FailureKind.MALFORMED_RECORD, index=index, detail=str(exc))
            )
            break

        chain.append(link)
        event = link.event
        schema_versions.add(event.schema_version)
        actors.add(event.identity.agent_id)

        if event.schema_version not in SUPPORTED_SCHEMA_VERSIONS:
            failures.append(
                VerificationFailure(
                    kind=FailureKind.SCHEMA_UNSUPPORTED,
                    index=index,
                    event_id=event.event_id,
                    sequence=event.sequence,
                    detail=(
                        f"schema version {event.schema_version} is not supported "
                        f"(this verifier understands {sorted(SUPPORTED_SCHEMA_VERSIONS)})"
                    ),
                )
            )

        try:
            recomputed: str | None = compute_chain_hash(previous_hash, event)
        except ValueError as exc:
            recomputed = None
            failures.append(
                VerificationFailure(
                    kind=FailureKind.CHAIN_BREAK,
                    index=index,
                    event_id=event.event_id,
                    sequence=event.sequence,
                    detail=f"digest could not be recomputed: {exc}",
                )
            )

        if recomputed is not None and recomputed != link.chain_hash:
            if link.previous_hash != previous_hash:
                detail = (
                    f"link points at {link.previous_hash[:16]}... but the preceding "
                    f"record hashes to {previous_hash[:16]}...; history does not join up"
                )
            else:
                detail = (
                    f"recorded digest {link.chain_hash[:16]}... does not match "
                    f"recomputed {recomputed[:16]}...; the event content changed"
                )
            failures.append(
                VerificationFailure(
                    kind=FailureKind.CHAIN_BREAK,
                    index=index,
                    event_id=event.event_id,
                    sequence=event.sequence,
                    detail=detail,
                )
            )

        if expected_sequence is not None and event.sequence != expected_sequence:
            failures.append(
                VerificationFailure(
                    kind=FailureKind.ORDERING_INVALID,
                    index=index,
                    event_id=event.event_id,
                    sequence=event.sequence,
                    detail=f"expected sequence {expected_sequence}, got {event.sequence}",
                )
            )
        expected_sequence = event.sequence + 1

        known_key = key_ring.public_key_for(event.identity.agent_id)
        if known_key is None:
            failures.append(
                VerificationFailure(
                    kind=FailureKind.UNKNOWN_ACTOR,
                    index=index,
                    event_id=event.event_id,
                    sequence=event.sequence,
                    detail=f"actor {event.identity.agent_id!r} is not in the key ring",
                )
            )
        elif known_key != link.actor_public_key:
            failures.append(
                VerificationFailure(
                    kind=FailureKind.KEY_MISMATCH,
                    index=index,
                    event_id=event.event_id,
                    sequence=event.sequence,
                    detail=(
                        f"record carries key {link.actor_public_key[:16]}... for "
                        f"{event.identity.agent_id!r}, but the ring holds {known_key[:16]}..."
                    ),
                )
            )

        verifying_key = known_key or link.actor_public_key
        try:
            message = bytes.fromhex(link.chain_hash)
            signature_ok = verify_signature(verifying_key, link.signature, message)
        except (ValueError, TypeError):
            signature_ok = False
        if not signature_ok:
            failures.append(
                VerificationFailure(
                    kind=FailureKind.SIGNATURE_INVALID,
                    index=index,
                    event_id=event.event_id,
                    sequence=event.sequence,
                    detail=(
                        f"signature does not verify for actor {event.identity.agent_id!r} "
                        "over this link's digest"
                    ),
                )
            )

        failures.extend(_verify_task_authority(event, key_ring, index))
        failures.extend(_verify_checkpoint_attestations(event, key_ring, index))

        if event.event_id in seen_event_ids:
            failures.append(
                VerificationFailure(
                    kind=FailureKind.DUPLICATE_EVENT_ID,
                    index=index,
                    event_id=event.event_id,
                    sequence=event.sequence,
                    detail=f"event_id first seen at index {seen_event_ids[event.event_id]}",
                )
            )
        else:
            seen_event_ids[event.event_id] = index

        previous_hash = link.chain_hash

    anchor_status, unanchored_suffix, anchor_failures = _verify_anchors(chain, anchors)
    failures.extend(anchor_failures)

    return VerificationResult(
        events=len(chain),
        failures=tuple(failures),
        anchor_status=anchor_status,
        unanchored_suffix=unanchored_suffix,
        head_hash=chain[-1].chain_hash if chain else None,
        key_ring_fingerprint=key_ring.fingerprint(),
        schema_versions=tuple(sorted(schema_versions)),
        actors=tuple(sorted(actors)),
    )


def _verify_task_authority(
    event: Event, key_ring: PublicKeyRing, index: int
) -> list[VerificationFailure]:
    payload = event.payload
    mandate = payload.get("mandate")
    if mandate is None:
        if "principal_id" in payload or "mandate_id" in payload:
            return [
                VerificationFailure(
                    kind=FailureKind.MANDATE_INVALID,
                    index=index,
                    event_id=event.event_id,
                    sequence=event.sequence,
                    detail="principal or mandate reference is present without a signed mandate",
                )
            ]
        return []
    if not isinstance(mandate, dict):
        return [
            VerificationFailure(
                kind=FailureKind.MANDATE_INVALID,
                index=index,
                event_id=event.event_id,
                sequence=event.sequence,
                detail="mandate is not an object",
            )
        ]

    principal_id = mandate.get("principal_id")
    principal_key = (
        key_ring.public_key_for(f"principal__{principal_id}")
        if isinstance(principal_id, str)
        else None
    )
    if principal_key is None:
        return [
            VerificationFailure(
                kind=FailureKind.PRINCIPAL_UNKNOWN,
                index=index,
                event_id=event.event_id,
                sequence=event.sequence,
                detail=f"mandate principal {principal_id!r} is not in the trusted key ring",
            )
        ]

    signed_fields = (
        "allowed_paths",
        "allowed_tools",
        "expires_at_us",
        "mandate_id",
        "principal_id",
        "task_id",
    )
    if any(field not in mandate for field in signed_fields):
        valid = False
    else:
        statement = {field: mandate[field] for field in signed_fields}
        try:
            valid = (
                mandate.get("signature") is not None
                and verify_statement(principal_key, mandate["signature"], MANDATE_DOMAIN, statement)
                and payload.get("principal_id") == principal_id
                and payload.get("mandate_id") == mandate.get("mandate_id")
                and event.identity.task_id == mandate.get("task_id")
            )
        except (TypeError, ValueError):
            valid = False
    if not valid:
        return [
            VerificationFailure(
                kind=FailureKind.MANDATE_INVALID,
                index=index,
                event_id=event.event_id,
                sequence=event.sequence,
                detail="mandate signature or task/principal/mandate binding is invalid",
            )
        ]

    return _verify_mandate_scope(event, mandate, index)


def _verify_mandate_scope(
    event: Event, mandate: dict[str, Any], index: int
) -> list[VerificationFailure]:
    """Check that each executed action is inside its signed task mandate."""
    payload = event.payload
    tool = payload.get("tool")
    outcome = payload.get("outcome")
    decision = payload.get("decision")
    violations: list[str] = []
    malformed: list[str] = []

    allowed_tools = mandate.get("allowed_tools")
    if (
        not isinstance(tool, str)
        or not isinstance(allowed_tools, list)
        or not allowed_tools
        or not all(isinstance(name, str) and name for name in allowed_tools)
    ):
        malformed.append("tool scope is missing or malformed")
    elif tool not in allowed_tools:
        violations.append(f"tool {tool!r} is outside the signed mandate")

    expires_at_us = mandate.get("expires_at_us")
    if isinstance(expires_at_us, bool) or not isinstance(expires_at_us, int):
        malformed.append("mandate expiry is malformed")
    elif event.timestamp_us >= expires_at_us:
        violations.append("event timestamp is at or after mandate expiry")

    allowed_paths = mandate.get("allowed_paths")
    if (
        not isinstance(allowed_paths, list)
        or not allowed_paths
        or not all(isinstance(path, str) and path for path in allowed_paths)
    ):
        malformed.append("allowed_paths is malformed")
    else:
        paths = list(event.paths)
        resources = payload.get("resources", [])
        if not isinstance(resources, list):
            malformed.append("resources is malformed")
            resources = []
        for resource in resources:
            if not isinstance(resource, dict) or not isinstance(resource.get("kind"), str):
                malformed.append("resource entry is malformed")
                continue
            if resource["kind"] != "path":
                violations.append("task mandate cannot authorize non-path resources")
            elif not isinstance(resource.get("name"), str):
                malformed.append("path resource is malformed")
            else:
                paths.append(resource["name"])
        if not paths:
            malformed.append("action has no recorded path resource")
        for path in paths:
            candidate = path_match_key(path)
            if not any(
                candidate == path_match_key(allowed)
                or candidate.startswith(path_match_key(allowed).rstrip("/") + "/")
                for allowed in allowed_paths
            ):
                violations.append(f"path {path!r} is outside the signed mandate")

    if not isinstance(decision, dict) or not isinstance(decision.get("allowed"), bool):
        malformed.append("policy decision is missing or malformed")
    elif not isinstance(outcome, str) or outcome not in ("executed", "denied", "failed"):
        malformed.append(f"outcome {outcome!r} is unknown")
    elif decision["allowed"] != (outcome != "denied"):
        malformed.append("outcome conflicts with the recorded policy decision")

    # An out-of-scope attempt is valid evidence only when its denied action is inspectable.
    if not malformed and (not violations or outcome == "denied"):
        return []
    return [
        VerificationFailure(
            kind=FailureKind.MANDATE_SCOPE_VIOLATION,
            index=index,
            event_id=event.event_id,
            sequence=event.sequence,
            detail="; ".join([*malformed, *violations]),
        )
    ]


def _verify_checkpoint_attestations(
    event: Event, key_ring: PublicKeyRing, index: int
) -> list[VerificationFailure]:
    payload = event.payload
    if "checkpoint_decisions" not in payload:
        return []
    decisions = payload["checkpoint_decisions"]
    if not isinstance(decisions, list):
        return [
            VerificationFailure(
                kind=FailureKind.REVIEWER_ATTESTATION_INVALID,
                index=index,
                event_id=event.event_id,
                sequence=event.sequence,
                detail="checkpoint_decisions is not a list",
            )
        ]

    failures: list[VerificationFailure] = []
    for decision in decisions:
        if not isinstance(decision, dict):
            failures.append(
                VerificationFailure(
                    kind=FailureKind.REVIEWER_ATTESTATION_INVALID,
                    index=index,
                    event_id=event.event_id,
                    sequence=event.sequence,
                    detail="checkpoint decision is not an object",
                )
            )
            continue
        if (
            not isinstance(decision.get("approved"), bool)
            or not isinstance(decision.get("reason"), str)
            or not isinstance(decision.get("checkpoint"), dict)
            or not isinstance(decision.get("resource"), dict)
        ):
            failures.append(
                VerificationFailure(
                    kind=FailureKind.REVIEWER_ATTESTATION_INVALID,
                    index=index,
                    event_id=event.event_id,
                    sequence=event.sequence,
                    detail="checkpoint decision has invalid fields",
                )
            )
            continue
        attestation = decision.get("attestation")
        if attestation is None and not decision.get("approved"):
            continue
        if not isinstance(attestation, dict):
            failures.append(
                VerificationFailure(
                    kind=FailureKind.REVIEWER_ATTESTATION_INVALID,
                    index=index,
                    event_id=event.event_id,
                    sequence=event.sequence,
                    detail="checkpoint approval has no reviewer attestation",
                )
            )
            continue

        reviewer_id = attestation.get("reviewer_id")
        reviewer_key = (
            key_ring.public_key_for(f"reviewer__{reviewer_id}")
            if isinstance(reviewer_id, str)
            else None
        )
        if reviewer_key is None:
            failures.append(
                VerificationFailure(
                    kind=FailureKind.REVIEWER_UNKNOWN,
                    index=index,
                    event_id=event.event_id,
                    sequence=event.sequence,
                    detail=f"reviewer {reviewer_id!r} is not in the trusted key ring",
                )
            )
            continue

        try:
            expected = checkpoint_statement(
                agent_id=event.identity.agent_id,
                task_id=event.identity.task_id,
                run_id=event.identity.run_id,
                principal_id=payload.get("principal_id"),
                mandate_id=payload.get("mandate_id"),
                tool=payload["tool"],
                decision_id=payload["decision_id"],
                timestamp_us=event.timestamp_us,
                checkpoint=decision["checkpoint"],
                resource=decision["resource"],
                approved=decision["approved"],
                reason=decision["reason"],
            )
            signature = attestation["signature"]
            valid = (
                payload["decision_id"] == event.event_id
                and attestation.get("statement") == expected
                and isinstance(signature, str)
                and verify_statement(reviewer_key, signature, CHECKPOINT_DOMAIN, expected)
                and decision.get("authenticated") is True
            )
        except (KeyError, TypeError, ValueError):
            valid = False
        if not valid:
            failures.append(
                VerificationFailure(
                    kind=FailureKind.REVIEWER_ATTESTATION_INVALID,
                    index=index,
                    event_id=event.event_id,
                    sequence=event.sequence,
                    detail="reviewer attestation signature or action binding is invalid",
                )
            )
    return failures
