from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from causalmesh import __version__
from causalmesh.accounts import AccountBook, AccountError, UsageMeter, tokens_from_completion
from causalmesh.claims import ClaimRegistry
from causalmesh.events.schema import EventIdentity, EventType
from causalmesh.gateway.tool import is_async_callable
from causalmesh.policy.checkpoints import AutoDenyHandler, SignedCheckpointHandler
from causalmesh.policy.resource import Resource, ResourceError
from causalmesh.sdk.errors import MissingResourceError, ToolNotFoundError, UnknownAgentError
from causalmesh.sdk.mesh import CausalMesh

from .auth import Principal, make_auth_checker
from .credentials import Credential, CredentialStore
from .errors import register_error_handlers
from .middleware import BodyLimitMiddleware
from .models import (
    CoverageResponse,
    CoverageTool,
    ExecuteRequest,
    ExecuteResponse,
    ToolListResponse,
    ToolMeta,
)
from .observability import RequestIdMiddleware

log = logging.getLogger(__name__)

# One megabyte covers any chat request a gate-and-record proxy should carry and
# any tool arguments an agent should send; a larger limit is the operator's call.
DEFAULT_MAX_BODY_BYTES = 1_048_576
_RUNTIME_INSTANCE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse to follow a redirect from the upstream.

    `urllib` re-sends the request headers to the redirect target, which would
    hand the upstream API key to whatever host the redirect names, and the
    allowlist only ever saw the host the operator configured.
    """

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_UPSTREAM = urllib.request.build_opener(_NoRedirect)


def _upstream_host(url: str) -> str:
    """The `host[:port]` an upstream URL connects to, refusing non-HTTP schemes.

    `urlopen` would read a `file://` URL as readily as an HTTP one, so the
    scheme is checked once at startup, as `HttpTransport` checks it. The host
    comes from the parsed URL rather than a string split: a `#` or `?` in the
    URL must not let text after it stand in for the host the allowlist sees.
    """
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() not in ("http", "https"):
        raise ValueError(
            f"refusing upstream URL with scheme {parts.scheme or '(none)'!r}: "
            "only http and https are permitted"
        )
    if not parts.hostname or parts.username is not None:
        raise ValueError("upstream URL must name a host and carry no credentials")
    return parts.hostname if parts.port is None else f"{parts.hostname}:{parts.port}"


def _forward(url: str, headers: dict[str, str], data: bytes) -> dict[str, Any]:
    """POST to the upstream and return its JSON object. Blocking: run it in a thread."""
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with _UPSTREAM.open(request, timeout=60) as response:  # nosec B310
        payload = json.loads(response.read())
    if not isinstance(payload, dict):
        raise ValueError("upstream did not return a JSON object")
    return payload


def _identity_source(principal: Principal) -> str:
    """`token-bound` when a credential named the agent, else `asserted`."""
    return "token-bound" if principal.agent_id else "asserted"


def _identity_fields(
    principal: Principal, runtime_instance_id: str | None = None
) -> dict[str, str]:
    """What the chain records about the caller: how the agent was established, and by what.

    `credential_id` is the operator's label for the token. It comes from
    configuration, so it is the same on every replay of the same run (nothing
    random, nothing time-based), and it is not derived from the token. It is
    left out when authentication is off, because then no credential acted.
    The runtime-instance id is an operator-assigned label, not attestation.
    """
    fields = {"identity_source": _identity_source(principal)}
    if principal.label:
        fields["credential_id"] = principal.label
    if runtime_instance_id is not None:
        fields["runtime_instance_id"] = runtime_instance_id
    return fields


def _not_ready_reasons(m: CausalMesh, *, shutting_down: bool) -> list[str]:
    """Why this session cannot take a call, as short stable codes (empty = ready)."""
    reasons: list[str] = []
    if shutting_down:
        reasons.append("shutting_down")
    try:
        if not m.agents:
            reasons.append("no_agent_keys")
        # The chain must be readable to be appended to.
        _ = m._relay.head_hash
        if m._gate is None:
            reasons.append("no_gate")
    except Exception:  # noqa: BLE001 - any failure here is "not ready", not a 500
        log.exception("readiness check failed")
        reasons.append("relay_unavailable")
    return reasons


def create_app(
    *,
    mesh: CausalMesh | None = None,
    config_path: str | os.PathLike[str] | None = None,
    api_tokens: set[str] | None = None,
    agent_tokens: Mapping[str, str] | None = None,
    auth_disabled: bool = False,
    runtime_instance_id: str | None = None,
    upstream_base_url: str | None = None,
    upstream_api_key: str | None = None,
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
    rate_limit_per_minute: int | None = None,
    credentials: Sequence[Credential] | None = None,
    tokens_file: str | os.PathLike[str] | None = None,
    clock: Callable[[], float] = time.time,
    accounts: AccountBook | None = None,
    usage: UsageMeter | None = None,
    claims_registry: ClaimRegistry | None = None,
    claims_run_id: str = "shared",
) -> FastAPI:
    """Application factory.

    Exactly one of `mesh` or `config_path` must be provided.
    `mesh` takes precedence when both are given (for testing).

    api_tokens: unbound bearer tokens. A holder may name any agent that has a
        key, so the agent is asserted, not proven (see `server/auth.py`).
    agent_tokens: `{agent_id: token}`. A token bound to one agent: the server
        takes the agent from the token and refuses a request that names another.
    credentials: labelled tokens, each with an optional agent binding and expiry
        (`server/credentials.py`). The label is recorded in the chain as
        `credential_id`; it is chosen by the operator and is never the token.
    runtime_instance_id: a stable operator-assigned label included in signed
        tool and chat events; it does not attest the physical host.
    tokens_file: a YAML or JSON file of credentials that is re-read when it
        changes, so a token can be revoked, added or rotated without a restart.
        A malformed reload keeps the last good set (see `server/credentials.py`).
    clock: seconds since the epoch, used to judge expiry; injectable for tests.
    auth_disabled: the explicit switch for dev mode (no auth).
    accounts: who pays for which agent's model calls (`causalmesh.accounts`).
        When given, a chat call is forwarded with the calling agent's own
        account's upstream key and counted against that account's daily
        limits; an agent with no account, or an account with no key, is
        refused rather than given anyone else's. `upstream_api_key` (one key
        for everyone) contradicts it and is refused. A chat call must come
        from a token bound to an agent, so a caller cannot name another
        person's agent to spend their account.
    usage: the per-account usage meter; one in memory is made when omitted.
    claims_registry: serve leases at `/v1/claims` so agents on several
        machines share one registry (`server/claims_api.py`).
    max_body_bytes: requests larger than this are refused with 413.
    rate_limit_per_minute: when set, at most this many requests a minute per
        credential, in this process, with 429 and `Retry-After` beyond it.

    Authentication is fail-closed: tokens, or `auth_disabled=True`, must be
    given, and giving both is a contradiction that is refused rather than
    resolved in favour of "no auth". `api_tokens=set()` refuses every request.
    The interactive docs and the OpenAPI schema are served only in dev mode.
    """
    if mesh is None and config_path is None:
        raise ValueError("Either mesh or config_path must be provided")
    tokens_given = (
        api_tokens is not None or bool(agent_tokens) or bool(credentials) or tokens_file is not None
    )
    if auth_disabled and tokens_given:
        raise ValueError("auth_disabled=True contradicts the tokens that were given")
    if not auth_disabled and not tokens_given:
        raise ValueError(
            "authentication is required: pass api_tokens={...}, agent_tokens={...}, "
            "credentials=[...] or tokens_file=..., or auth_disabled=True to serve "
            "without it (dev only)"
        )
    if max_body_bytes < 1:
        raise ValueError("max_body_bytes must be at least 1")
    if runtime_instance_id is not None and (
        not isinstance(runtime_instance_id, str)
        or not _RUNTIME_INSTANCE_ID.fullmatch(runtime_instance_id)
    ):
        raise ValueError(
            "runtime_instance_id must be 1-64 letters, digits, or . _ : -, starting with a letter or digit"
        )
    upstream_host = _upstream_host(upstream_base_url) if upstream_base_url else None
    if accounts is not None and upstream_api_key:
        raise ValueError(
            "upstream_api_key gives every agent one shared key, which contradicts accounts; "
            "name each account's key in the accounts file instead"
        )
    if mesh is None:
        mesh = CausalMesh.from_config(str(config_path))
    unknown_agents = sorted(
        (set(agent_tokens or {}) | {c.agent_id for c in credentials or () if c.agent_id})
        - set(mesh.agents)
    )
    if unknown_agents:
        raise ValueError(
            f"agent_tokens names agents this session has no key for: {unknown_agents}; "
            "declare them under `roles` in causalmesh.yaml"
        )

    if accounts is not None:
        stray = sorted(accounts.agents - set(mesh.agents))
        if stray:
            raise ValueError(
                f"the accounts file names agents this session has no key for: {stray}; "
                "declare them under `roles` in causalmesh.yaml"
            )
        if usage is None:
            usage = UsageMeter(clock=clock)

    store = (
        CredentialStore()
        if auth_disabled
        else CredentialStore.from_config(
            api_tokens,
            agent_tokens,
            credentials=credentials or (),
            tokens_file=tokens_file,
            clock=clock,
            known_agents=set(mesh.agents),
        )
    )
    auth_dep = make_auth_checker(
        None, None, rate_limit_per_minute=rate_limit_per_minute, store=store
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        # Uvicorn has stopped accepting connections and drained (or timed out
        # on) the requests in flight by now. The evidence is in memory, so say
        # what is being discarded rather than let the operator assume a flush.
        app.state.shutting_down = True
        log.info(
            "shutting down; %d recorded event(s) live in this process only and are discarded",
            len(app.state.mesh.audit_events()),
        )

    app = FastAPI(
        title="CausalMesh Gateway",
        version=__version__,
        description="FastAPI transport layer over CausalMesh authorization",
        # The schema names every route and field. With auth on, that is
        # information for exactly the callers who have not proved anything.
        docs_url="/docs" if auth_disabled else None,
        redoc_url="/redoc" if auth_disabled else None,
        openapi_url="/openapi.json" if auth_disabled else None,
        lifespan=lifespan,
    )
    app.add_middleware(BodyLimitMiddleware, max_bytes=max_body_bytes)
    # Added last, so outermost: the id is set before, and the header added
    # after, everything else, including the body limit's own 413.
    app.add_middleware(RequestIdMiddleware)
    register_error_handlers(app)

    # Store state on app state for access in routes
    app.state.mesh = mesh
    app.state.upstream_base_url = upstream_base_url
    app.state.upstream_api_key = upstream_api_key
    app.state.shutting_down = False
    # For the operator's process: `serve` asks it to reload on SIGHUP and feeds
    # its `secrets()` to the log redactor.
    app.state.credentials = store
    app.state.auth_disabled = auth_disabled
    app.state.runtime_instance_id = runtime_instance_id
    app.state.accounts = accounts
    app.state.usage = usage
    if claims_registry is not None:
        from .claims_api import make_claims_router

        app.include_router(
            make_claims_router(
                claims_registry,
                run_id=claims_run_id,
                auth_dep=auth_dep,
                known_agents=set(mesh.agents),
            )
        )

    # `CausalMesh` is not thread-safe: the relay's chain head, the gate's
    # verdict list and the event counter are plain state, and a call reads
    # them on both sides of the handler. Sync handlers run in a thread so a
    # slow one does not stall the event loop, and this lock is what stops two
    # calls interleaving on that state. Executions are therefore serial, which
    # is also what keeps the chain in one order.
    exec_lock = asyncio.Lock()

    def _require_agent(principal: Principal, requested: str | None) -> None:
        """A token bound to an agent cannot be used to act as another."""
        if principal.agent_id is not None and requested not in (None, principal.agent_id):
            log.warning(
                "refused: a token bound to %r asked to act as %r", principal.agent_id, requested
            )
            raise HTTPException(status_code=403, detail="this token is bound to a different agent")

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> JSONResponse:
        """Whether this process can take a gated call right now.

        `/health` says the process is up. This says it can do the job: the
        session holds signing keys, the relay's chain is readable, and the
        server is not shutting down. It needs no token and names no agent,
        tool or count, so the answer reveals nothing to a caller who has not
        authenticated.
        """
        reasons = _not_ready_reasons(app.state.mesh, shutting_down=app.state.shutting_down)
        if reasons:
            return JSONResponse(
                status_code=503, content={"status": "not_ready", "reasons": reasons}
            )
        return JSONResponse(status_code=200, content={"status": "ready"})

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        # Legacy compatibility route for tests/serve.py
        m: CausalMesh = app.state.mesh
        return {"ok": True, "run_id": m.run_id}

    @app.get("/v1/coverage", response_model=CoverageResponse)
    async def coverage(principal: Principal = Depends(auth_dep)) -> CoverageResponse:  # noqa: B008
        """Report this deployment's mediated surface and explicit coverage limits."""
        m: CausalMesh = app.state.mesh
        contract = m.contract
        checkpoint_policy = m._gate.policy
        checkpoint_handler = checkpoint_policy.checkpoint_handler
        has_checkpoints = bool(contract.checkpoints)
        if not has_checkpoints:
            checkpoint_mode = "no_rules"
            checkpoint_handler_kind = "none"
        elif isinstance(checkpoint_handler, AutoDenyHandler):
            checkpoint_mode = "auto_deny"
            checkpoint_handler_kind = "auto_deny"
        else:
            checkpoint_mode = "handler_configured"
            checkpoint_handler_kind = (
                "signed" if isinstance(checkpoint_handler, SignedCheckpointHandler) else "custom"
            )
        reviewer_attestations_enabled = (
            has_checkpoints
            and isinstance(checkpoint_handler, SignedCheckpointHandler)
            and checkpoint_policy.require_authenticated_checkpoints
            and checkpoint_policy.trusted_reviewers.get(checkpoint_handler.signing_key.actor_id)
            == checkpoint_handler.signing_key.public_key_hex
        )
        contract_constraints_configured = bool(
            contract.contested
            or contract.budgets
            or contract.checkpoints
            or any(role.owns or role.allow is not None or role.budget for role in contract.roles)
        )
        constraints_configured = contract_constraints_configured or m._mandate_id is not None
        if app.state.auth_disabled:
            identity_mode = "development_no_auth"
        elif principal.agent_id is not None:
            identity_mode = "token_bound_agent"
        else:
            identity_mode = "caller_asserted"

        tools: list[CoverageTool] = []
        for name in sorted(m.registered_tools()):
            tool = m.get_tool(name)
            tools.append(
                CoverageTool(
                    name=name,
                    kind=tool.kind,
                    declared_mutating=tool.mutating,
                    handler_behavior_verified=False,
                    resource_scope_declared=bool(tool.resource_args),
                    resource_scope_mode=(
                        "explicit" if tool.resource_args else "legacy_path_fallback_possible"
                    ),
                )
            )
        known_uncovered = [
            "Agent actions that do not pass through this gateway's registered tools.",
            "The gateway cannot prove that its event chain contains every action taken outside its boundary.",
            "A trusted signing key proves key use, not the physical identity of the person using it.",
            "The chain has no external anchor to prove that a valid suffix was not removed.",
        ]
        if tools:
            known_uncovered.append(
                "Tool behavior is not inspected; mutability and resource declarations are operator configuration, not proof of handler effects."
            )
        if any(not tool.declared_mutating for tool in tools):
            known_uncovered.append(
                "Tools declared non-mutating bypass contract policy checks; a signed task mandate may still restrict them."
            )
        if any(tool.resource_scope_mode == "legacy_path_fallback_possible" for tool in tools):
            known_uncovered.append(
                "Tools without explicit resource declarations rely on a deprecated path-only fallback; non-path argument names are not inferred."
            )
        return CoverageResponse(
            status="partial",
            policy={
                "contract_loaded": True,
                "contract_arm": contract.arm,
                "policy_enforcing": m.enforcing,
                "policy_constraints_configured": constraints_configured,
                "contract_constraints_configured": contract_constraints_configured,
                "policy_posture": (
                    "enforcing_with_constraints"
                    if m.enforcing and constraints_configured
                    else "enforcing_permissive"
                    if m.enforcing
                    else "observe_only"
                ),
                "signed_mandate_enforced": m._mandate_id is not None,
                "budget_rules_configured": bool(contract.budgets)
                or any(role.budget for role in contract.roles),
                "checkpoint_rules_configured": has_checkpoints,
                "checkpoint_mode": checkpoint_mode,
                "checkpoint_handler_kind": checkpoint_handler_kind,
                "authenticated_reviewer_attestations_enabled": reviewer_attestations_enabled,
                "checkpoint_decisions_enforced": has_checkpoints and m.enforcing,
                "checkpoint_approvals_can_execute": reviewer_attestations_enabled and m.enforcing,
                "exclusive_claim_registry_configured": m.claim_registry is not None,
            },
            identity={
                "mode": identity_mode,
                "agent_id": principal.agent_id,
                "runtime_instance_id": app.state.runtime_instance_id,
                "runtime_instance_id_source": (
                    "operator_configured"
                    if app.state.runtime_instance_id is not None
                    else "unknown"
                ),
                "human_identity_verified": False,
            },
            integration={
                "registered_tools": [tool.model_dump() for tool in tools],
                "tool_execution_mediated": bool(tools),
                "mutating_tools_policy_gated": sum(tool.declared_mutating for tool in tools),
                "explicitly_resource_scoped_mutating_tools": sum(
                    tool.declared_mutating and tool.resource_scope_declared for tool in tools
                ),
                "chat_upstream_forwarding": app.state.upstream_base_url is not None,
            },
            evidence={
                "events_signed": True,
                "chain_persisted": m._store is not None,
                "offline_export_supported": True,
                "external_anchor_configured": False,
            },
            known_uncovered=known_uncovered,
        )

    @app.get("/v1/tools", response_model=ToolListResponse, dependencies=[Depends(auth_dep)])
    async def list_tools() -> ToolListResponse:
        m: CausalMesh = app.state.mesh
        tools = [ToolMeta(**m.get_tool(t).to_dict()) for t in m.registered_tools()]
        return ToolListResponse(tools=tools)

    @app.post("/v1/tools/{tool_name}/execute", response_model=ExecuteResponse)
    async def execute_tool(
        tool_name: str,
        body: ExecuteRequest,
        principal: Principal = Depends(auth_dep),  # noqa: B008
    ) -> ExecuteResponse:
        m: CausalMesh = app.state.mesh
        _require_agent(principal, body.agent_id)
        # Look up first to give 404 before any execution attempt
        try:
            tool = m.get_tool(tool_name)
        except ToolNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        # How the agent was established, recorded on the event so a reader of
        # the chain can tell a credential from a claim (as chat events do).
        annotations = _identity_fields(principal, app.state.runtime_instance_id)
        if accounts is not None:
            owner = accounts.account_of(body.agent_id)
            if owner is not None:
                annotations["account_id"] = owner.account_id

        try:
            async with exec_lock:
                if is_async_callable(tool.handler):
                    result = await m.execute_async(
                        agent_id=body.agent_id,
                        tool=tool_name,
                        arguments=body.arguments,
                        annotations=annotations,
                    )
                else:
                    result = await run_in_threadpool(
                        functools.partial(
                            m.execute,
                            agent_id=body.agent_id,
                            tool=tool_name,
                            arguments=body.arguments,
                            annotations=annotations,
                        )
                    )
        except UnknownAgentError as exc:
            raise HTTPException(status_code=400, detail="unknown agent") from exc
        except MissingResourceError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        if result.denied:
            raise HTTPException(
                status_code=403,
                detail={
                    "message": result.reason,
                    "rule": result.rule,
                    "event_id": result.event_id,
                    "recorded": result.recorded,
                },
            )

        reason = result.reason
        if result.failed:
            # The handler's exception text can carry paths, queries and secrets.
            # The client learns that it failed and how; the text is in the log.
            log.warning("tool %r failed for agent %r: %s", tool_name, body.agent_id, result.reason)
            reason = f"the tool raised {result.reason.split(':', 1)[0]}"

        value: Any = None
        value_omitted: str | None = None
        if result.executed and result.value is not None:
            try:
                # Plain JSON types only. `jsonable_encoder` would fall back to
                # `vars(obj)` for an arbitrary object, so a handler that returned
                # a client or a connection would send its attributes, credentials
                # included, to the caller.
                value = json.loads(json.dumps(result.value, allow_nan=False))
            except (TypeError, ValueError) as exc:
                # The tool has run and been recorded; failing the response now
                # would tell the client it did not.
                value_omitted = (
                    f"not plain JSON ({type(exc).__name__}); return str, numbers, lists or dicts"
                )

        return ExecuteResponse(
            allowed=result.allowed,
            executed=result.executed,
            denied=result.denied,
            failed=result.failed,
            tool=result.tool,
            agent_id=result.agent_id,
            event_id=result.event_id,
            recorded=result.recorded,
            reason=reason,
            rule=result.rule,
            audit_error=result.audit_error,
            would_refuse=result.would_refuse,
            value=value,
            value_omitted=value_omitted,
        )

    @app.post("/v1/chat/completions")
    async def chat_completions(
        request: Request,
        principal: Principal = Depends(auth_dep),  # noqa: B008
    ) -> JSONResponse:
        m: CausalMesh = app.state.mesh
        upstream_url = app.state.upstream_base_url
        upstream_key = app.state.upstream_api_key

        try:
            body = await request.json()
        except Exception as exc:
            return JSONResponse(status_code=400, content={"error": f"invalid JSON body: {exc}"})
        if not isinstance(body, dict):
            return JSONResponse(
                status_code=400, content={"error": "request body must be a JSON object"}
            )
        # `model` is signed into the chain, which has no canonical form for
        # floats; a client-supplied one must not be able to fail the write.
        model = body.get("model", "")
        if not isinstance(model, str):
            return JSONResponse(status_code=400, content={"error": "`model` must be a string"})

        requested = body.get("causalmesh_agent")
        if requested is not None and not isinstance(requested, str):
            return JSONResponse(
                status_code=400, content={"error": "`causalmesh_agent` must be a string"}
            )
        _require_agent(principal, requested or None)

        # The caller names the agent (or the token does), so an agent this
        # session has no key for must be refused here, as `/execute` refuses
        # it. Left to the gate it would match no role, skip that role's
        # allowlist, and be forwarded with no record of the call.
        agent_id = principal.agent_id or requested or m.agent_id
        if agent_id not in m.agents:
            return JSONResponse(
                status_code=400,
                content={
                    "error": {
                        "message": "agent is not known to this session",
                        "type": "causalmesh_unknown_agent",
                    }
                },
            )

        # Accounts: whose credential and allowance this call uses. Decided
        # before the gate so that a refusal here is recorded like any other.
        account = None
        account_refusal: tuple[int, str, str] | None = None
        if accounts is not None:
            account = accounts.account_of(agent_id)
            if principal.agent_id is None and not app.state.auth_disabled:
                account_refusal = (
                    403,
                    "account-binding",
                    "accounts are configured, so a chat call needs a token bound to an agent; "
                    "an unbound token could name any person's agent and spend their account",
                )
            elif account is None:
                account_refusal = (
                    403,
                    "account",
                    f"agent {agent_id!r} belongs to no account, so it has no credential of its "
                    "own; it is never given another account's",
                )

        # Gate and record under the lock, so this cannot interleave with a tool
        # call mutating the same chain. The upstream call is made after it.
        async with exec_lock:
            # The session's logical clock, the one `/execute` is stamped on.
            # The wall time is kept for the unsigned envelope only.
            now_us, wall_us = m._gateway._stamp(None)
            if account_refusal is not None:
                allowed = False
                reason = account_refusal[2]
                rule = account_refusal[1]
            elif not upstream_url:
                allowed = True
                reason = "no upstream configured; recorded only"
                rule = "no-upstream"
            else:
                try:
                    resource = Resource.endpoint(upstream_host or "")
                    verdict = m._gate.policy.check(
                        agent_id=agent_id, resource=resource, now_us=now_us
                    )
                    allowed = verdict.allowed
                    reason = verdict.reason
                    rule = verdict.rule
                except ResourceError as exc:
                    allowed = False
                    reason = str(exc)
                    rule = "malformed"
                if allowed and account is not None:
                    try:
                        has_key = account.upstream_api_key() is not None
                    except AccountError as exc:
                        has_key = False
                        log.warning("account %r credential unusable: %s", account.account_id, exc)
                    if not has_key:
                        allowed = False
                        rule = "account-credential"
                        reason = (
                            f"account {account.account_id!r} has no usable upstream key; "
                            "the call is refused rather than sent on another account's"
                        )
                    else:
                        decision = app.state.usage.admit(account)
                        if not decision.allowed:
                            allowed = False
                            rule = decision.rule
                            reason = decision.reason

            identity = EventIdentity(
                experiment_id="serve",
                task_id="serve",
                run_id=m.run_id,
                agent_id=agent_id,
                arm=m._contract.arm,
            )
            # The id is the gateway's own counter, so it is reproducible, cannot
            # collide with a tool call's id, and resumes with a persisted chain.
            event_id = m._gateway.reserve_event_id(agent_id)
            ingested = m._relay.ingest(
                event_id=event_id,
                agent_id=agent_id,
                event_type=EventType.INTENT if allowed else EventType.FAILURE,
                identity=identity,
                timestamp_us=now_us,
                payload={
                    "model": model,
                    "allowed": allowed,
                    "reason": reason,
                    "rule": rule,
                    # How the agent was established, and by which credential,
                    # so a reader of the chain can tell a claim from a credential.
                    **_identity_fields(principal, app.state.runtime_instance_id),
                    **({"account_id": account.account_id} if account is not None else {}),
                },
            )
            if ingested.accepted:
                m._gateway._wall_times[event_id] = wall_us

        if allowed and not ingested.accepted:
            # Gated and recorded is the promise. A call that could not be recorded
            # is not forwarded: the alternative is an action with no evidence.
            log.error("could not record an allowed call for %r: %s", agent_id, ingested.reason)
            return JSONResponse(
                status_code=503,
                content={
                    "error": {
                        "message": "the call could not be recorded, so it was not forwarded",
                        "type": "causalmesh_audit_unavailable",
                    }
                },
            )

        if not allowed:
            status_code = (
                402
                if rule in ("allowlist", "ceiling", "budget")
                else 429
                if rule == "account-limit"
                else 403
            )
            return JSONResponse(
                status_code=status_code,
                content={
                    "error": {
                        "message": reason,
                        "type": "causalmesh_refused",
                        "rule": rule,
                    }
                },
                headers={"X-CausalMesh-Verdict": "refused"},
            )

        # Forward or stub
        if not upstream_url:
            completion = {
                "id": "causalmesh-stub",
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "[causalmesh] no upstream configured; call was gated and recorded only",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "causalmesh": {"gated": True, "upstream": None},
            }
            return JSONResponse(
                status_code=200, content=completion, headers={"X-CausalMesh-Verdict": "allowed"}
            )

        url = upstream_url.rstrip("/") + "/v1/chat/completions"
        headers = {"Content-Type": "application/json"}
        if account is not None:
            # Read again at send time: the account's own key, never the operator's.
            try:
                upstream_key = account.upstream_api_key()
            except AccountError:
                upstream_key = None
            if not upstream_key:
                return JSONResponse(
                    status_code=403,
                    content={
                        "error": {
                            "message": "the account's upstream key disappeared before sending",
                            "type": "causalmesh_refused",
                            "rule": "account-credential",
                        }
                    },
                )
        if upstream_key:
            headers["Authorization"] = f"Bearer {upstream_key}"

        try:
            payload = await run_in_threadpool(_forward, url, headers, json.dumps(body).encode())
        except (OSError, ValueError) as exc:
            # URLError, HTTPError and socket timeouts are OSError; a body that
            # is not JSON is ValueError. Either way the call was allowed and
            # recorded but produced no reply, which is a gateway failure, not
            # a success carrying an error message. The detail (which can name
            # the upstream host) stays in the log.
            log.warning("upstream failed for agent %r: %s: %s", agent_id, type(exc).__name__, exc)
            message = (
                f"upstream returned HTTP {exc.code}"
                if isinstance(exc, urllib.error.HTTPError)
                else f"upstream request failed ({type(exc).__name__})"
            )
            return JSONResponse(
                status_code=502,
                content={"error": {"message": message, "type": "causalmesh_upstream_error"}},
            )

        if account is not None:
            app.state.usage.settle(account, tokens=tokens_from_completion(payload))
            payload.setdefault("causalmesh", {})["account_id"] = account.account_id
        payload.setdefault("causalmesh", {})["gated"] = True
        return JSONResponse(
            status_code=200, content=payload, headers={"X-CausalMesh-Verdict": "allowed"}
        )

    return app
