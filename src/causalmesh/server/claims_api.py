"""Leases over HTTP: one claim registry for agents on several machines (backlog (i)).

The registry is SQLite, which serialises writers within one filesystem.
Agents on two machines, or in two containers without a shared volume, did
not see each other's leases. `serve --claims-db PATH` now puts that registry
behind the server's own authentication, so every machine asks one process,
and `enforcement.claims.url` points the hook and the SDK at it
(`causalmesh.claims.remote.RemoteClaimRegistry`).

Who may act for whom follows the rest of the server: a token bound to an
agent acts only as that agent; an unbound token names the agent (asserted).
Times are the server's wall clock, never the client's, so machines with
skewed clocks agree on expiry. Fences make a partitioned holder that comes
back after its lease was taken lose: its stale fence is refused.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from causalmesh.claims import ClaimRegistry

from .auth import Principal

MAX_LEASE_MINUTES = 24 * 60


class AcquireBody(BaseModel):
    agent_id: str | None = None
    paths: list[str] = Field(min_length=1, max_length=256)
    minutes: float = Field(default=15.0, gt=0, le=MAX_LEASE_MINUTES)


class ClaimIdsBody(BaseModel):
    agent_id: str | None = None
    claim_ids: list[str] = Field(min_length=1, max_length=256)
    minutes: float = Field(default=15.0, gt=0, le=MAX_LEASE_MINUTES)


class CheckBody(BaseModel):
    agent_id: str | None = None
    path: str = Field(min_length=1, max_length=4096)
    fence: int | None = Field(default=None, ge=0)
    # A real write attempt that was refused is recorded; a question is not.
    record_denial: bool = False


def _claim(c: Any) -> dict[str, Any] | None:
    return None if c is None else {**c.to_dict(), "fence": c.fence}


def make_claims_router(
    registry: ClaimRegistry,
    *,
    run_id: str,
    auth_dep: Callable[..., Any],
    known_agents: set[str],
    clock_us: Callable[[], int] = lambda: time.time_ns() // 1000,
) -> APIRouter:
    router = APIRouter(prefix="/v1/claims")
    authenticated = Depends(auth_dep)

    def _agent(principal: Principal, requested: str | None) -> str:
        if principal.agent_id is not None:
            if requested not in (None, principal.agent_id):
                raise HTTPException(403, "this token is bound to a different agent")
            return principal.agent_id
        if not requested:
            raise HTTPException(400, "agent_id is required with a token not bound to an agent")
        if requested not in known_agents:
            raise HTTPException(400, "agent is not known to this session")
        return requested

    @router.post("/acquire")
    async def acquire(body: AcquireBody, principal: Principal = authenticated) -> dict[str, Any]:
        agent = _agent(principal, body.agent_id)
        outcomes = await run_in_threadpool(
            registry.acquire_many,
            claim_prefix=f"http-{uuid.uuid4().hex[:12]}",
            paths=body.paths,
            agent_id=agent,
            run_id=run_id,
            now_us=clock_us(),
            duration_us=int(body.minutes * 60_000_000),
        )
        return {
            "granted": all(o.granted for o in outcomes),
            "claims": [
                {
                    "granted": o.granted,
                    "reason": o.reason,
                    "claim": _claim(o.claim),
                    "holder": _claim(o.holder),
                }
                for o in outcomes
            ],
        }

    @router.post("/release")
    async def release(body: ClaimIdsBody, principal: Principal = authenticated) -> dict[str, Any]:
        agent = _agent(principal, body.agent_id)
        results = [
            await run_in_threadpool(
                registry.release, claim_id=cid, agent_id=agent, now_us=clock_us()
            )
            for cid in body.claim_ids
        ]
        return {"results": [{"granted": r.granted, "reason": r.reason} for r in results]}

    @router.post("/renew")
    async def renew(body: ClaimIdsBody, principal: Principal = authenticated) -> dict[str, Any]:
        agent = _agent(principal, body.agent_id)
        results = [
            await run_in_threadpool(
                registry.renew,
                claim_id=cid,
                agent_id=agent,
                now_us=clock_us(),
                duration_us=int(body.minutes * 60_000_000),
            )
            for cid in body.claim_ids
        ]
        return {
            "results": [
                {"granted": r.granted, "reason": r.reason, "claim": _claim(r.claim)}
                for r in results
            ]
        }

    @router.post("/check")
    async def check(body: CheckBody, principal: Principal = authenticated) -> dict[str, Any]:
        agent = _agent(principal, body.agent_id)
        now = clock_us()
        outcome = await run_in_threadpool(
            registry.may_write,
            path=body.path,
            agent_id=agent,
            run_id=run_id,
            now_us=now,
            fence=body.fence,
        )
        if not outcome.granted and body.record_denial:
            await run_in_threadpool(
                registry.record_denial,
                path=body.path,
                requesting_agent=agent,
                run_id=run_id,
                now_us=now,
                holder=outcome.holder,
                reason=outcome.reason,
            )
        return {
            "granted": outcome.granted,
            "reason": outcome.reason,
            "holder": _claim(outcome.holder),
        }

    @router.get("")
    async def active(principal: Principal = authenticated) -> dict[str, Any]:
        claims = await run_in_threadpool(registry.active_claims, run_id=run_id, now_us=clock_us())
        return {"run_id": run_id, "claims": [_claim(c) for c in claims]}

    return router
