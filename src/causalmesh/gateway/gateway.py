"""The ToolGateway: routes tool calls through the existing lifecycle boundary.

``ToolGateway`` is the bridge between the developer-facing SDK and the
existing CausalMesh enforcement infrastructure:

    Developer
        ↓  gateway.execute(agent_id, tool_name, arguments)
    ToolGateway
        ↓  ToolCall(tool, agent_id, paths, arguments)
    LifecycleBoundary.invoke
        ↓  gate.check(call, now_us)
    ContractGate / PolicyGate
        ↓  ALLOW or DENY
    handler(**arguments)  ← only reached when allowed
        ↓
    GatewayResult

**Security invariant**: the handler is called *only* inside
``LifecycleBoundary.invoke``, which checks the gate before calling the
executor.  ``ToolGateway`` never calls the handler directly.

**Evidence**: every call (allowed *and* denied) is recorded via the
relay supplied to ``ToolGateway``.  Denied calls appear as FAILURE
events, exactly as the existing ``ToolExecutor`` in ``tools/executor.py``
does — the gateway reuses the same pattern without duplicating the
event-emission logic by delegating to the relay directly.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from contextlib import suppress
from typing import Any

from causalmesh.events.schema import EventIdentity, EventType, utc_now_micros
from causalmesh.hooks.lifecycle import (
    GateDecision,
    LifecycleBoundary,
    ToolCall,
    ToolOutcome,
    ToolResult as InternalToolResult,
)
from causalmesh.hooks.policy_gate import ContractGate
from causalmesh.policy.gate import Verdict
from causalmesh.policy.ledger import Ledger, Reservation
from causalmesh.policy.resource import Resource, ResourceKind
from causalmesh.relay import Relay

from .clock import DEFAULT_CLOCK_BASE_US, DEFAULT_CLOCK_TICK_US, LogicalClock
from .resolver import ResourceResolver
from .result import GatewayResult
from .tool import Tool

__all__ = ["ToolGateway"]

# SDK event types for gateway-registered tools
_MUTATING_EVENT_TYPE = EventType.WRITE
_READ_EVENT_TYPE = EventType.READ
_FAILURE_EVENT_TYPE = EventType.FAILURE


class ToolGateway:
    """Registry and execution router for developer-registered tools.

    One instance serves one agent (or all agents in single-agent setups).
    The gateway maintains a registry of ``Tool`` objects and routes every
    call through the provided ``LifecycleBoundary``.

    Args:
        boundary:   The lifecycle boundary that owns gate + recording.
        relay:      The event relay for audit recording.
        agent_id:   Default agent id (can be overridden per call).
        identity_factory: Callable ``(agent_id) -> EventIdentity`` for
                    building event identity when emitting.
        gate:       The ``ContractGate`` behind ``boundary``, when there is
                    one.  Supplying it lets a result report the refusal an
                    unenforced arm recorded but did not act on.
        ledger:     Where consumption is recorded once a spend or budget call
                    has run.  Without one, a declared total cannot be enforced
                    and the gate refuses the call (see ``Gate(require_ledger)``).
        clock_base_us, clock_tick_us:
                    The logical clock that stamps the signed chain, the gate
                    and the ledger: ``base + n * tick`` for the n-th call.
                    Constants by default, so two identical sessions produce
                    identical chains.  The wall-clock time of each call is
                    kept apart, in ``wall_times()``, and never signed.
    """

    def __init__(
        self,
        *,
        boundary: LifecycleBoundary,
        relay: Relay,
        agent_id: str = "sdk-agent",
        identity_factory: Any | None = None,
        gate: ContractGate | None = None,
        ledger: Ledger | None = None,
        clock_base_us: int = DEFAULT_CLOCK_BASE_US,
        clock_tick_us: int = DEFAULT_CLOCK_TICK_US,
        mandate: Any | None = None,
        mandate_path_key: Callable[[str], str] | None = None,
        policy_version: str | None = None,
    ) -> None:
        self._ledger = ledger
        self.clock = LogicalClock(base_us=clock_base_us, tick_us=clock_tick_us)
        self._wall_times: dict[str, int] = {}
        self._boundary = boundary
        self._relay = relay
        self._agent_id = agent_id
        self._identity_factory = identity_factory
        self._gate = gate
        self._mandate = mandate
        self._mandate_path_key = mandate_path_key
        self._policy_version = policy_version
        self._tools: dict[str, Tool] = {}
        self._event_counter = 0
        self._event_counter_lock = threading.Lock()
        # Emission is the one step that must be serial: the event counter and
        # the relay's chain. Reservation and the handler run concurrently.
        self._emit_lock = threading.Lock()
        self._resolver = ResourceResolver()

    # ------------------------------------------------------------------ #
    # Registration                                                        #
    # ------------------------------------------------------------------ #

    def register(self, tool: Tool) -> None:
        """Add a tool to the registry.

        Overwrites silently when the same name is registered twice so
        that hot-reload patterns work without errors.
        """
        if not isinstance(tool, Tool):
            raise TypeError(f"expected Tool, got {type(tool).__name__}")
        self._tools[tool.name] = tool

    def registered_tools(self) -> list[str]:
        """Names of all registered tools, sorted."""
        return sorted(self._tools)

    def get_tool(self, name: str) -> Tool:
        """Fetch a registered tool by name.

        Raises:
            ToolNotFoundError: When the tool is not registered.
        """
        from causalmesh.sdk.errors import ToolNotFoundError

        if name not in self._tools:
            raise ToolNotFoundError(
                f"tool {name!r} is not registered. "
                f"Known tools: {self.registered_tools() or ['(none)']}"
            )
        return self._tools[name]

    def _require_known_agent(self, agent_id: str) -> None:
        """Refuse a call the relay holds no signing key for, before anything runs.

        Shared by ``execute`` and ``execute_async`` so the two cannot drift:
        an agent that cannot be recorded must not reach the gate or the
        handler on either path.
        """
        from causalmesh.sdk.errors import UnknownAgentError

        if not self._relay.has_key(agent_id):
            raise UnknownAgentError(
                f"agent {agent_id!r} has no signing key in this session, so its "
                f"calls cannot be recorded. Known agents: {list(self._relay.actors)}. "
                "Declare it under `roles` in causalmesh.yaml or pass it in `agents=`."
            )

    # ------------------------------------------------------------------ #
    # Execution                                                           #
    # ------------------------------------------------------------------ #

    def execute(
        self,
        agent_id: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        paths: tuple[str, ...] | None = None,
        now_us: int | None = None,
        annotations: Mapping[str, str] | None = None,
    ) -> GatewayResult:
        """Route one tool call through the boundary and return the result.

        The handler is **never** called before the gate allows it.
        Denied calls are recorded in the relay and returned as a
        ``GatewayResult`` with ``denied=True``.

        Args:
            agent_id:   The agent making the call.
            tool_name:  Name of a registered tool.
            arguments:  Keyword arguments forwarded to the handler.
            paths:      Paths the call touches (for gate + event).
                        When omitted, extracted from ``arguments`` if
                        a ``"path"`` key is present.
            now_us:     Timestamp override (for deterministic tests).
            annotations: Extra string fields recorded on the call's event, for
                        the transport to say how the call arrived (the HTTP
                        server records ``identity_source``).  They are
                        signed into the chain, so they must be reproducible:
                        no clock, host or random value.  A key the gateway
                        already writes (``tool``, ``outcome``, ...) is never
                        overridden.

        Raises:
            ToolNotFoundError: When ``tool_name`` is not registered.
            UnknownAgentError: When the relay holds no key for ``agent_id``.
                Checked before the gate, so the handler never runs for a
                call that could not be recorded.
        """
        from causalmesh.sdk.errors import ToolNotFoundError

        if tool_name not in self._tools:
            raise ToolNotFoundError(
                f"tool {tool_name!r} is not registered. "
                f"Known tools: {self.registered_tools() or ['(none)']}"
            )
        self._require_known_agent(agent_id)

        tool = self._tools[tool_name]
        args = dict(arguments or {})
        ts, wall_us = self._stamp(now_us)

        # Extract paths using ResourceResolver instead of guessing "path".
        if paths is None:
            paths = self._resolver.resolve(tool, args)
        resources = self._resolver.resolve_resources(tool, args)

        # Override is_mutating based on the Tool's own declaration.
        # LifecycleBoundary only gates calls whose .is_mutating is True,
        # which uses the MUTATING_TOOLS frozenset.  For SDK tools we need
        # to honour the Tool.mutating flag instead.
        # Wrap the tool call so the boundary respects the Tool's mutating flag.
        aware_call: Any = _MutatingAwareCall(  # duck-typed ToolCall; see its docstring
            tool=tool_name,
            agent_id=agent_id,
            paths=paths,
            arguments=args,
            resources=resources,
            _mutating=tool.mutating,
            reservations=[],
        )

        import inspect

        if inspect.iscoroutinefunction(tool.handler):
            raise TypeError(
                f"Tool {tool_name!r} has an asynchronous handler. "
                f"Use execute_async() instead of execute()."
            )

        decision_id = self.reserve_event_id(agent_id)
        aware_call.decision_id = decision_id

        def executor(c: ToolCall) -> Any:
            return tool.handler(**c.arguments)

        checks_before = len(self._gate.verdicts) if self._gate is not None else 0
        try:
            internal_result = self._invoke(aware_call, executor, resources, now_us=ts)
            shadow = self._shadow_refusal(checks_before)

            event_id, audit_error = self._emit_event(
                internal_result,
                event_id=decision_id,
                agent_id=agent_id,
                ts=ts,
                mutating=tool.mutating,
                shadow=shadow,
                annotations=annotations,
            )
            if event_id is not None:
                self._wall_times[event_id] = wall_us
            audit_error = self._record_consumption(
                internal_result,
                resources,
                agent_id,
                ts,
                event_id,
                audit_error,
                holds=aware_call.reservations,
                spend_on_error=tool.spend_on_error,
            )
        finally:
            # An interrupt or cancellation skips the settle above: what is still
            # held goes back rather than staying counted against the allowance.
            self._release_holds(aware_call.reservations)
        return GatewayResult(
            internal_result, event_id=event_id, audit_error=audit_error, shadow=shadow
        )

    def _stamp(self, now_us: int | None) -> tuple[int, int]:
        """``(logical time, wall time)`` for one call.

        The first is signed, gated and ledgered; the second is for the
        envelope only.  A caller-supplied ``now_us`` is used as given, and the
        clock moves past it so later calls stay in order.
        """
        wall_us = utc_now_micros()
        ts = self.clock.tick() if now_us is None else self.clock.observe(now_us)
        return ts, wall_us

    def wall_times(self) -> dict[str, int]:
        """Wall-clock microseconds of each recorded call, by event id.

        Not signed and not reproducible: it belongs in the unsigned envelope.
        An event with no entry has no known wall time (unknown, not zero).
        """
        return dict(self._wall_times)

    def _shadow_refusal(self, checks_before: int) -> Verdict | None:
        """The first refusal this call's checks recorded but did not enforce."""
        if self._gate is None:
            return None
        for verdict in self._gate.verdicts[checks_before:]:
            if verdict.detail.get("would_refuse") is True:
                return verdict
        return None

    async def execute_async(
        self,
        *,
        agent_id: str,
        tool: str,
        arguments: dict[str, Any] | None = None,
        paths: tuple[str, ...] | None = None,
        now_us: int | None = None,
        annotations: Mapping[str, str] | None = None,
    ) -> GatewayResult:
        """Route an async tool call through the policy boundary.

        Raises the same ``ToolNotFoundError`` and ``UnknownAgentError`` as
        ``execute()``, before the gate or the handler is reached.
        """
        from causalmesh.sdk.errors import ToolNotFoundError

        if tool not in self._tools:
            raise ToolNotFoundError(
                f"tool {tool!r} is not registered. "
                f"Known tools: {self.registered_tools() or ['(none)']}"
            )
        self._require_known_agent(agent_id)

        tool_obj = self._tools[tool]
        args = dict(arguments or {})
        ts, wall_us = self._stamp(now_us)

        if paths is None:
            paths = self._resolver.resolve(tool_obj, args)
        resources = self._resolver.resolve_resources(tool_obj, args)

        aware_call: Any = _MutatingAwareCall(  # duck-typed ToolCall; see its docstring
            tool=tool,
            agent_id=agent_id,
            paths=paths,
            arguments=args,
            resources=resources,
            _mutating=tool_obj.mutating,
            reservations=[],
        )
        decision_id = self.reserve_event_id(agent_id)
        aware_call.decision_id = decision_id

        import inspect

        async def async_executor(c: ToolCall) -> Any:
            # Optionally support synchronous handlers in execute_async
            if inspect.iscoroutinefunction(tool_obj.handler):
                return await tool_obj.handler(**c.arguments)
            else:
                return tool_obj.handler(**c.arguments)

        checks_before = len(self._gate.verdicts) if self._gate is not None else 0
        try:
            refusal = self._mandate_refusal(tool, paths, resources, ts)
            internal_result = (
                InternalToolResult(
                    call=aware_call,
                    outcome=ToolOutcome.DENIED,
                    decision=refusal,
                )
                if refusal is not None
                else await self._boundary.invoke_async(aware_call, async_executor, now_us=ts)
            )
            shadow = self._shadow_refusal(checks_before)

            event_id, audit_error = self._emit_event(
                internal_result,
                event_id=decision_id,
                agent_id=agent_id,
                ts=ts,
                mutating=tool_obj.mutating,
                shadow=shadow,
                annotations=annotations,
            )
            if event_id is not None:
                self._wall_times[event_id] = wall_us
            audit_error = self._record_consumption(
                internal_result,
                resources,
                agent_id,
                ts,
                event_id,
                audit_error,
                holds=aware_call.reservations,
                spend_on_error=tool_obj.spend_on_error,
            )
        finally:
            self._release_holds(aware_call.reservations)
        return GatewayResult(
            internal_result, event_id=event_id, audit_error=audit_error, shadow=shadow
        )

    def _record_consumption(
        self,
        result: InternalToolResult,
        resources: tuple[Resource, ...],
        agent_id: str,
        ts: int,
        event_id: str | None,
        audit_error: str | None,
        *,
        holds: list[Reservation] | None = None,
        spend_on_error: bool = False,
    ) -> str | None:
        """Settle what a spend or budget call reserved: commit it or give it back.

        The gate reserved each declared total before the handler ran (see
        `Gate.check(holds=...)`), so two callers cannot both spend the same
        remainder. Here the reservation meets what happened:

        - the handler returned: the hold becomes a recorded entry;
        - the handler raised: the hold is released and nothing is recorded,
          unless the tool says `spend_on_error`, in which case the amount
          counts as spent (a tool that cannot tell whether the money left
          chooses which way to be wrong: under-count by default, over-count
          on request);
        - the call was refused: the gate already released its holds, and
          anything left is released here.

        A resource with no hold (no total is declared for it, or the gate
        is unenforced before the budget rule ran) is recorded directly after
        a successful call, as before. A ledger that cannot be written is
        reported on the result rather than raised, so it cannot mask the
        outcome; a hold whose commit failed stays counted, which fails closed.
        """
        if self._ledger is None:
            return audit_error
        pending = list(holds or ())
        if holds is not None:
            holds.clear()
        spent = result.outcome == ToolOutcome.EXECUTED or (
            result.outcome == ToolOutcome.FAILED and spend_on_error
        )
        if not spent:
            self._release_holds(pending)
            return audit_error
        for resource in resources:
            if resource.kind not in (ResourceKind.SPEND, ResourceKind.BUDGET):
                continue
            hold = next((h for h in pending if h.resource == resource), None)
            try:
                if hold is not None:
                    pending.remove(hold)
                    self._ledger.commit(hold, now_us=ts, reference=event_id)
                else:
                    self._ledger.record(
                        agent_id=agent_id, resource=resource, now_us=ts, reference=event_id
                    )
            except Exception as exc:  # noqa: BLE001 - see docstring
                note = f"ledger: {type(exc).__name__}: {exc}"
                audit_error = note if audit_error is None else f"{audit_error}; {note}"
        self._release_holds(pending)
        return audit_error

    def _mandate_refusal(
        self,
        tool: str,
        paths: tuple[str, ...],
        resources: tuple[Resource, ...],
        now_us: int,
    ) -> GateDecision | None:
        return (
            self._mandate.refusal(
                tool=tool,
                resources=(*resources, *(Resource.path(path) for path in paths)),
                now_us=now_us,
                path_key=self._mandate_path_key,
            )
            if self._mandate is not None
            else None
        )

    def _invoke(
        self,
        call: ToolCall,
        executor: Callable[[ToolCall], Any],
        resources: tuple[Resource, ...],
        *,
        now_us: int,
    ) -> InternalToolResult:
        refusal = self._mandate_refusal(call.tool, call.paths, resources, now_us)
        if refusal is not None:
            return InternalToolResult(call=call, outcome=ToolOutcome.DENIED, decision=refusal)
        return self._boundary.invoke(call, executor, now_us=now_us)

    def _release_holds(self, holds: list[Reservation]) -> None:
        """Give back every reservation in `holds`, and empty it. Never raises."""
        if self._ledger is not None:
            for hold in holds:
                with suppress(Exception):
                    self._ledger.release(hold)
        holds.clear()

    # ------------------------------------------------------------------ #
    # Event emission (mirrors tools/executor.py pattern)                  #
    # ------------------------------------------------------------------ #

    def _next_event_id(self, agent_id: str) -> str:
        # Locked: two threads must never draw the same id, or the relay would
        # refuse the second as a duplicate and that call would go unrecorded.
        with self._event_counter_lock:
            self._event_counter += 1
            return f"sdk_{agent_id}_{self._event_counter:06d}"

    def reserve_event_id(self, agent_id: str) -> str:
        """Draw the next event id from this gateway's counter.

        For records the SDK writes itself (a checkpoint decision, a lease), so
        every id in a session comes from one counter and none can collide.
        """
        return self._next_event_id(agent_id)

    def resume_event_counter(self, last_used: int) -> None:
        """Continue numbering after `last_used`, for a chain resumed from disk.

        Without this a restarted session would issue ``sdk_<agent>_000001``
        again and the verifier would report a duplicate event id.  The counter
        only ever moves forward.
        """
        with self._event_counter_lock:
            self._event_counter = max(self._event_counter, last_used)

    def _identity_for(self, agent_id: str) -> EventIdentity:
        if self._identity_factory is not None:
            result = self._identity_factory(agent_id)
            return result  # type: ignore[return-value,no-any-return]
        # Fallback: minimal valid identity
        return EventIdentity(
            experiment_id="sdk-run",
            task_id="sdk-task",
            run_id="sdk-run-001",
            agent_id=agent_id,
            arm="C3",
        )

    def _emit_event(
        self,
        result: InternalToolResult,
        *,
        event_id: str,
        agent_id: str,
        ts: int,
        mutating: bool,
        shadow: Verdict | None = None,
        annotations: Mapping[str, str] | None = None,
    ) -> tuple[str | None, str | None]:
        """Emit one event to the relay for this result.

        Mirrors the pattern in ``tools/executor.py:ToolExecutor._emit``.
        Executed calls emit as WRITE or READ according to the tool's own
        ``mutating`` declaration; denied and failed calls emit as FAILURE.

        Returns ``(event_id, None)`` when recorded and ``(None, reason)``
        when not, so a missing record is reported rather than silent.
        """
        identity = self._identity_for(agent_id)
        resources: tuple[Resource, ...] = getattr(result.call, "resources", ())

        if result.outcome == ToolOutcome.EXECUTED:
            event_type = _MUTATING_EVENT_TYPE if mutating else _READ_EVENT_TYPE
            payload: dict[str, Any] = {
                "decision_id": event_id,
                "decision": _decision_payload(result),
                "tool": result.call.tool,
                "outcome": "executed",
            }
            if shadow is not None:
                payload["would_refuse"] = True
                payload["shadow_rule"] = shadow.rule
                payload["shadow_reason"] = shadow.reason
            if resources:
                payload["resources"] = [resource.to_dict() for resource in resources]
        else:
            event_type = _FAILURE_EVENT_TYPE
            payload = {
                "decision_id": event_id,
                "decision": _decision_payload(result),
                "tool": result.call.tool,
                "outcome": str(result.outcome),
                "reason": (
                    result.decision.reason
                    if result.outcome == ToolOutcome.DENIED and result.decision
                    else (result.error or "")
                ),
            }
            if result.outcome == ToolOutcome.DENIED and result.decision:
                payload["holder_agent"] = result.decision.holder_agent
                payload["blocked_path"] = result.decision.blocked_path
                if result.decision.rule:
                    payload["rule"] = result.decision.rule
            if resources:
                payload["resources"] = [resource.to_dict() for resource in resources]

        if self._mandate is not None:
            payload["mandate"] = self._mandate.to_dict()
        if self._policy_version is not None:
            payload["policy_version"] = self._policy_version
        if result.decision is not None:
            checkpoint_decisions = result.decision.detail.get("checkpoint_decisions")
            if checkpoint_decisions:
                payload["checkpoint_decisions"] = checkpoint_decisions

        for key, value in (annotations or {}).items():
            payload.setdefault(key, value)

        try:
            with self._emit_lock:
                ingested = self._relay.ingest(
                    event_id=event_id,
                    agent_id=agent_id,
                    event_type=event_type,
                    identity=identity,
                    timestamp_us=ts,
                    paths=result.call.paths,
                    parent_id=None,
                    payload=payload,
                )
        except Exception as exc:  # noqa: BLE001 — relay errors must not mask tool results
            return None, f"{type(exc).__name__}: {exc}"
        if not ingested.accepted:
            # The call outcome stands; the missing record is reported on
            # the result instead of raised, so it cannot mask the outcome.
            return None, ingested.reason or "the relay refused the event"
        return event_id, None


def _decision_payload(result: InternalToolResult) -> dict[str, Any]:
    decision = result.decision
    return {
        "allowed": decision.allowed
        if decision is not None
        else result.outcome != ToolOutcome.DENIED,
        "reason": decision.reason if decision is not None else "",
        "rule": decision.rule if decision is not None else "",
    }


class _MutatingAwareCall:
    """A ToolCall-compatible object that honours Tool.mutating.

    ``ToolCall`` uses ``slots=True`` + ``frozen=True`` which makes subclassing
    unreliable across Python implementations.  This duck-typed stand-in satisfies
    the same interface ``LifecycleBoundary.invoke`` needs without inheriting.
    """

    __slots__ = (
        "_mutating",
        "agent_id",
        "arguments",
        "decision_id",
        "paths",
        "reservations",
        "resources",
        "tool",
    )

    def __init__(
        self,
        *,
        tool: str,
        agent_id: str,
        paths: tuple[str, ...] = (),
        arguments: dict[str, Any] | None = None,
        resources: tuple[Resource, ...] = (),
        _mutating: bool = False,
        reservations: list[Reservation] | None = None,
        decision_id: str = "",
    ) -> None:
        # Totals the gate reserved for this call, committed or released by the
        # gateway once the handler has run. `None` asks the gate for a check only.
        self.reservations = reservations
        self.tool = tool
        self.agent_id = agent_id
        self.paths = paths
        self.arguments = arguments or {}
        self.decision_id = decision_id
        self.resources = resources
        self._mutating = _mutating

    @property
    def is_mutating(self) -> bool:
        return self._mutating
