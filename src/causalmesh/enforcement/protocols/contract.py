"""Protocol 3, `contract`: every write goes through the gate and the shared claim registry.

This is what the Claude Code hook used to do for `Write` and `Edit` only,
without leases (backlog (a)) and under one identity for every session
(backlog (j)). Here it covers every write the call makes, shell writes
included, asks the gate with the claim registry attached and the wall clock
the leases were taken on, and records a denial when another session's lease
refuses a real attempt (`record_denial`, never on a question).
"""

from __future__ import annotations

from pathlib import Path

from causalmesh.enforcement.core import Decision, EnforcementContext, ToolCall
from causalmesh.enforcement.protocols.boundary import resolve
from causalmesh.enforcement.shell import analyse

NAME = "contract"


class ContractProtocol:
    name = NAME

    def evaluate(self, call: ToolCall, context: EnforcementContext) -> Decision | None:
        contract = context.contract
        if contract is None:
            return None
        from causalmesh.policy import Gate, Resource

        writes = list(call.writes)
        if call.command is not None:
            analysis = analyse(call.command)
            if analysis.parse_error is None:
                writes.extend(analysis.writes)
        if not writes and not call.hosts:
            return None

        base = contract.source.parent if contract.source is not None else context.root
        base = resolve(str(base), Path("/"))
        gate = Gate(
            contract,
            run_id=context.config.claims.run_id,
            enforcing=contract.arm == "C3",
            registry=context.registry or context.remote_claims,  # type: ignore[arg-type]
        )
        now_us = context.clock_us()
        for path in writes:
            target = resolve(path, call.cwd)
            try:
                name = str(target.relative_to(base)).replace("\\", "/") or "."
            except ValueError:
                name = str(target)
            verdict = gate.check(
                agent_id=call.agent_id, resource=Resource.path(name), now_us=now_us
            )
            if verdict.refused:
                if verdict.rule == "claim" and context.remote_claims is not None:
                    # The coordinator records it, on its own clock.
                    context.remote_claims.may_write(
                        path=name, agent_id=call.agent_id, record_denial=True
                    )
                elif verdict.rule == "claim" and context.registry is not None:
                    holder = context.registry.check(
                        path=name, run_id=context.config.claims.run_id, now_us=now_us
                    )
                    context.registry.record_denial(
                        path=name,
                        requesting_agent=call.agent_id,
                        run_id=context.config.claims.run_id,
                        now_us=now_us,
                        holder=holder,
                        reason=verdict.reason,
                    )
                return Decision(False, NAME, verdict.rule, verdict.reason)
        for host in call.hosts:
            verdict = gate.check(
                agent_id=call.agent_id, resource=Resource.endpoint(host), now_us=now_us
            )
            if verdict.refused:
                return Decision(False, NAME, verdict.rule, verdict.reason)
        return Decision(True, NAME, "contract", "the contract allows it")
