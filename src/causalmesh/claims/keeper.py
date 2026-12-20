"""Automatic lease renewal: a holder that is still working keeps its paths.

Backlog (d): leases were extended only by an explicit `renew`, so a holder
working longer than its lease lost the path with no warning. `LeaseKeeper`
renews a set of claims on a background thread every `interval_s`, and stops
when the work is done (leaving the `with` block releases the claims). If a
renewal is refused (the lease already lapsed and someone else took the
path), the keeper records it in `lost` and stops renewing that claim; the
holder's next write then carries a stale fence and is refused
(`ClaimRegistry.may_write(fence=...)`), which is how a lapsed holder is
stopped rather than merely warned.

When the holder stops (crashes, or the keeper is stopped without release),
the path frees itself within one lease duration plus one interval: the
lease is simply no longer extended.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable
from types import TracebackType

from causalmesh.claims.registry import Claim, ClaimRegistry


class LeaseKeeper:
    def __init__(
        self,
        registry: ClaimRegistry,
        claims: Iterable[Claim],
        *,
        interval_s: float,
        duration_us: int,
        clock_us: Callable[[], int] = lambda: time.time_ns() // 1000,
        release_on_exit: bool = True,
    ) -> None:
        if interval_s <= 0:
            raise ValueError("interval_s must be positive")
        if duration_us <= int(interval_s * 1_000_000):
            raise ValueError(
                "the lease must outlast the renewal interval, or it lapses between renewals"
            )
        self.registry = registry
        self.claims = {c.claim_id: c for c in claims}
        self.interval_s = interval_s
        self.duration_us = duration_us
        self.clock_us = clock_us
        self.release_on_exit = release_on_exit
        self.lost: dict[str, str] = {}
        self.renewals = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def renew_once(self) -> None:
        for claim_id, claim in list(self.claims.items()):
            if claim_id in self.lost:
                continue
            outcome = self.registry.renew(
                claim_id=claim_id,
                agent_id=claim.agent_id,
                now_us=self.clock_us(),
                duration_us=self.duration_us,
            )
            if outcome.granted:
                self.renewals += 1
            else:
                self.lost[claim_id] = outcome.reason

    def _run(self) -> None:
        while not self._stop.wait(self.interval_s):
            self.renew_once()

    def start(self) -> LeaseKeeper:
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._run, name="causalmesh-lease-keeper", daemon=True
            )
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
            self._thread = None

    def __enter__(self) -> LeaseKeeper:
        return self.start()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.stop()
        if self.release_on_exit:
            for claim_id, claim in self.claims.items():
                if claim_id not in self.lost:
                    self.registry.release(
                        claim_id=claim_id, agent_id=claim.agent_id, now_us=self.clock_us()
                    )
