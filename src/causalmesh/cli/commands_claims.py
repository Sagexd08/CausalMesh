"""`causalmesh claims` - take, renew, release and list leases in the shared registry.

The registry the hook consults (`enforcement.claims.database`). A session
takes a lease before editing a contested file, and every other session's
write to it is refused until the lease is released or runs out. Leases use
the wall clock, so sessions in different processes agree on expiry.
"""

from __future__ import annotations

import os
import time
import uuid
from pathlib import Path
from typing import Annotated

import typer

from causalmesh.cli._output import Exit, emit, fail, out_console, table

app = typer.Typer(help="Leases in the shared claim registry.", no_args_is_help=True)

AgentOpt = Annotated[
    str | None, typer.Option("--agent", help="Agent id (default: CAUSALMESH_AGENT_ID).")
]
JsonOpt = Annotated[bool, typer.Option("--json", help="Machine-readable output.")]


def _registry_and_run():  # type: ignore[no-untyped-def]
    from causalmesh.claims import ClaimRegistry
    from causalmesh.enforcement import EnforcementConfig
    from causalmesh.policy import Contract

    contract = Contract.find(Path.cwd())
    if contract is None or contract.source is None:
        fail("no causalmesh.yaml found", hint="Run this inside the shared workspace.")
        raise typer.Exit(Exit.USAGE)
    config = EnforcementConfig.from_dict(contract.enforcement, base=contract.source.parent)
    if config.claims.database is None:
        fail(
            "the contract names no claim database",
            hint="Set enforcement.claims.database in causalmesh.yaml.",
        )
        raise typer.Exit(Exit.USAGE)
    return ClaimRegistry(config.claims.database), config.claims.run_id


def _agent(agent: str | None) -> str:
    value = agent or os.environ.get("CAUSALMESH_AGENT_ID")
    if not value:
        fail(
            "no agent id", hint="Pass --agent or start the session with `causalmesh accounts exec`."
        )
        raise typer.Exit(Exit.USAGE)
    return value


def _now_us() -> int:
    return time.time_ns() // 1000


@app.command("acquire")
def acquire_command(
    paths: Annotated[list[str], typer.Argument(help="Paths, relative to causalmesh.yaml.")],
    agent: AgentOpt = None,
    minutes: Annotated[float, typer.Option("--minutes", help="Lease length.")] = 15.0,
    json_output: JsonOpt = False,
) -> None:
    """Take every path or none of them (one transaction)."""
    registry, run_id = _registry_and_run()
    outcomes = registry.acquire_many(
        claim_prefix=f"cli-{uuid.uuid4().hex[:12]}",
        paths=paths,
        agent_id=_agent(agent),
        run_id=run_id,
        now_us=_now_us(),
        duration_us=int(minutes * 60_000_000),
    )
    registry.close()
    granted = all(o.granted for o in outcomes)
    payload = [
        {
            "path": (o.claim.path if o.claim else None),
            "granted": o.granted,
            "claim_id": o.claim.claim_id if o.claim else None,
            "fence": o.claim.fence if o.claim else None,
            "reason": o.reason,
        }
        for o in outcomes
    ]
    if not emit({"granted": granted, "claims": payload}, as_json=json_output):
        rendered = table("claims", ["granted", "claim", "fence", "reason"])
        for row in payload:
            rendered.add_row(
                str(row["granted"]), str(row["claim_id"]), str(row["fence"]), str(row["reason"])
            )
        out_console.print(rendered)
    raise typer.Exit(Exit.OK if granted else Exit.FAILED)


@app.command("release")
def release_command(
    claim_ids: Annotated[list[str], typer.Argument(help="Claim ids from `acquire`.")],
    agent: AgentOpt = None,
) -> None:
    """Release leases you hold."""
    registry, _ = _registry_and_run()
    agent_id = _agent(agent)
    failed = 0
    for claim_id in claim_ids:
        outcome = registry.release(claim_id=claim_id, agent_id=agent_id, now_us=_now_us())
        if not outcome.granted:
            failed += 1
            fail(outcome.reason)
    registry.close()
    raise typer.Exit(Exit.OK if not failed else Exit.FAILED)


@app.command("renew")
def renew_command(
    claim_ids: Annotated[list[str], typer.Argument(help="Claim ids from `acquire`.")],
    agent: AgentOpt = None,
    minutes: Annotated[float, typer.Option("--minutes", help="New lease length from now.")] = 15.0,
) -> None:
    """Extend leases you still hold. An expired lease cannot be renewed."""
    registry, _ = _registry_and_run()
    agent_id = _agent(agent)
    failed = 0
    for claim_id in claim_ids:
        outcome = registry.renew(
            claim_id=claim_id,
            agent_id=agent_id,
            now_us=_now_us(),
            duration_us=int(minutes * 60_000_000),
        )
        if not outcome.granted:
            failed += 1
            fail(outcome.reason)
    registry.close()
    raise typer.Exit(Exit.OK if not failed else Exit.FAILED)


@app.command("list")
def list_command(json_output: JsonOpt = False) -> None:
    """Live leases in the shared registry."""
    registry, run_id = _registry_and_run()
    claims = registry.active_claims(run_id=run_id, now_us=_now_us())
    registry.close()
    rows = [{**c.to_dict(), "fence": c.fence} for c in claims]
    if emit({"run_id": run_id, "claims": rows}, as_json=json_output):
        return
    rendered = table(
        f"live leases ({run_id})", ["path", "agent", "claim", "fence", "expires_at_us"]
    )
    for c in claims:
        rendered.add_row(c.path, c.agent_id, c.claim_id, str(c.fence), str(c.expires_at_us))
    out_console.print(rendered)
