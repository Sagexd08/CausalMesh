"""Per-account usage, so one account's agents cannot spend another account's allowance.

Usage is counted per account per UTC day. It is wall-clock dependent by
nature, so it lives here and never in the signed chain (AGENTS.md: nothing
non-reproducible is signed). The chain records *which* account a call was
made under; this records how much of the day's allowance that account has
used.

A request is admitted in two steps, so concurrent calls cannot overspend:
`admit` reserves one request (and refuses if a limit is already reached),
then `settle` adds the tokens and dollars the call actually used. A call
that never settles still counts as one request: a refused or failed upstream
call cost the account a slot, which is the conservative reading.

With `path` set the counts persist in SQLite, so a restart does not hand
every account a fresh allowance. Amounts are stored as strings and summed in
Python (AGENTS.md: money is `Decimal`, never summed in SQL).
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from causalmesh.accounts.model import Account


@dataclass(frozen=True)
class UsageDecision:
    """Whether an account may make one more call, and if not, which limit stopped it."""

    allowed: bool
    account_id: str
    limit: str | None = None
    reason: str = ""

    @property
    def rule(self) -> str:
        return "account-limit" if not self.allowed else "account"


@dataclass(frozen=True)
class UsageSnapshot:
    account_id: str
    day: str
    requests: int
    tokens: int
    usd: Decimal

    def to_dict(self) -> dict[str, object]:
        return {
            "account_id": self.account_id,
            "day": self.day,
            "requests": self.requests,
            "tokens": self.tokens,
            "usd": str(self.usd),
        }


class UsageMeter:
    """Thread-safe daily counters per account, optionally persisted."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._mem: dict[tuple[str, str], list[object]] = {}
        self._db: sqlite3.Connection | None = None
        if path is not None:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS account_usage ("
                " account_id TEXT NOT NULL, day TEXT NOT NULL,"
                " requests INTEGER NOT NULL, tokens INTEGER NOT NULL, usd TEXT NOT NULL,"
                " PRIMARY KEY (account_id, day))"
            )

    def _day(self) -> str:
        return datetime.fromtimestamp(self._clock(), tz=UTC).strftime("%Y-%m-%d")

    def _read(self, account_id: str, day: str) -> tuple[int, int, Decimal]:
        if self._db is not None:
            row = self._db.execute(
                "SELECT requests, tokens, usd FROM account_usage WHERE account_id = ? AND day = ?",
                (account_id, day),
            ).fetchone()
            if row is None:
                return 0, 0, Decimal(0)
            return int(row[0]), int(row[1]), Decimal(row[2])
        entry = self._mem.get((account_id, day))
        if entry is None:
            return 0, 0, Decimal(0)
        return int(entry[0]), int(entry[1]), Decimal(str(entry[2]))  # type: ignore[call-overload]

    def _write(self, account_id: str, day: str, requests: int, tokens: int, usd: Decimal) -> None:
        if self._db is not None:
            self._db.execute(
                "INSERT INTO account_usage (account_id, day, requests, tokens, usd)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(account_id, day) DO UPDATE SET"
                " requests = excluded.requests, tokens = excluded.tokens, usd = excluded.usd",
                (account_id, day, requests, tokens, str(usd)),
            )
        else:
            self._mem[(account_id, day)] = [requests, tokens, usd]

    def snapshot(self, account: Account | str) -> UsageSnapshot:
        account_id = account if isinstance(account, str) else account.account_id
        with self._lock:
            day = self._day()
            requests, tokens, usd = self._read(account_id, day)
        return UsageSnapshot(account_id, day, requests, tokens, usd)

    def admit(self, account: Account) -> UsageDecision:
        """Reserve one request against `account`, or refuse and say which limit is spent."""
        limits = account.limits
        with self._lock:
            day = self._day()
            requests, tokens, usd = self._read(account.account_id, day)
            refusal: tuple[str, str] | None = None
            if limits.requests_per_day is not None and requests >= limits.requests_per_day:
                refusal = (
                    "requests_per_day",
                    f"{requests} of {limits.requests_per_day} requests used today",
                )
            elif limits.tokens_per_day is not None and tokens >= limits.tokens_per_day:
                refusal = (
                    "tokens_per_day",
                    f"{tokens} of {limits.tokens_per_day} tokens used today",
                )
            elif limits.usd_per_day is not None and usd >= limits.usd_per_day:
                refusal = ("usd_per_day", f"${usd} of ${limits.usd_per_day} used today")
            if refusal is not None:
                return UsageDecision(
                    allowed=False,
                    account_id=account.account_id,
                    limit=refusal[0],
                    reason=f"account {account.account_id!r} has reached its daily limit: "
                    f"{refusal[1]} (UTC day {day})",
                )
            self._write(account.account_id, day, requests + 1, tokens, usd)
        return UsageDecision(allowed=True, account_id=account.account_id)

    def settle(
        self, account: Account, *, tokens: int | None = None, usd: Decimal | None = None
    ) -> None:
        """Add what an admitted call actually used. `None` means not reported, not zero."""
        if isinstance(usd, float):
            raise TypeError("usd must be a Decimal, never a float")
        with self._lock:
            day = self._day()
            requests, used_tokens, used_usd = self._read(account.account_id, day)
            self._write(
                account.account_id,
                day,
                requests,
                used_tokens + max(0, int(tokens or 0)),
                used_usd + (usd if usd is not None else Decimal(0)),
            )

    def close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None


def tokens_from_completion(payload: object) -> int | None:
    """Total tokens an OpenAI-compatible completion reports, or `None` if it reports none."""
    if not isinstance(payload, dict):
        return None
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return None
    total = usage.get("total_tokens")
    if isinstance(total, int) and not isinstance(total, bool):
        return total
    parts = [
        usage.get(k)
        for k in ("prompt_tokens", "completion_tokens", "input_tokens", "output_tokens")
    ]
    numbers = [p for p in parts if isinstance(p, int) and not isinstance(p, bool)]
    return sum(numbers) if numbers else None
