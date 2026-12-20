# Claims and leases

Spec §19, §20, §21. Claims are the **enforcement** half of the experiment.
C3 differs from C2 by exactly one thing — before an agent may write to a
path, it must not be blocked by another agent's live claim — so this
mechanism is what makes the C2→C3 contrast measure enforcement rather than
noise.

Status: describes the registry as implemented (Step 4 of `docs/PLAN.md`).
The write gate in the tool layer consults it through the claim rule
(`Gate._rule_claim`, `src/causalmesh/policy/gate.py:373-397`), but only when
the `Gate` is built with a `ClaimRegistry`. The SDK does so when the session
is given `claims=` (`src/causalmesh/sdk/mesh.py:770`); The native hook,
`causalmesh hook claude-code`, does so when the contract names
`enforcement.claims.database` or `enforcement.claims.url`; the legacy `causalmesh policy
check --stdin` adapter builds its `Gate` without one
(`src/causalmesh/cli/commands_policy.py:179`) and refuses on declared
ownership only. Fencing, renewal, atomic multi-path acquire and the
cross-machine coordinator were built on 2026-12-20 (below, and
`docs/backlog.md` "Status updates of 2026-12-20"); the status of each claim made for this mechanism is in
`docs/claims-ledger.md`.

## The invariant

> At most one valid writer claim may exist for a path at any instant.

"Valid" means **granted, not released, and not expired**. All three
conditions are evaluated on every read, against a caller-supplied clock.

The invariant is verified three ways, because each falsifies something
different:

| Level | Test | What it can falsify |
|---|---|---|
| Sequential | `tests/unit/test_claims.py` | Ordinary logic errors |
| Threaded | `test_exactly_one_thread_wins_a_contested_path` (2/4/8/16 contenders) | Races inside the transaction boundary |
| **Cross-process** | `test_exactly_one_process_wins_a_contested_path` | A lock that does not survive the process boundary |
| Generated schedules | `test_no_schedule_can_produce_two_live_claims_on_a_path` | Interleavings nobody wrote by hand |

The cross-process level is the one that matters. Agents run as separate OS
processes (§11), so an in-process lock would enforce nothing across the very
boundary the experiment puts them on — a threads-only test could pass with a
mechanism that fails in the real configuration.

## Why SQLite with `BEGIN IMMEDIATE`

§19 requires transactional storage rather than an in-memory lock. The
mechanism is `BEGIN IMMEDIATE`, which takes the database write lock at
statement start rather than on first write. Without it, two callers could
both read "no holder" before either inserted, and both would be granted the
same path.

Two implementation details follow from real failures, not from theory:

**Thread-local connections.** A `sqlite3.Connection` may only be used by the
thread that created it. Passing `check_same_thread=False` would silence the
error while leaving the connection genuinely unsafe under concurrent use, so
each thread gets its own connection and serialization stays where it belongs
— in SQLite's write lock, which works across threads and processes alike.
Every connection is tracked so `close()` can release those opened by threads
that have since finished; without that the registry leaks a file handle per
worker.

**`:memory:` is backed by a temporary file.** A plain in-memory database is
private to its connection, so threads would each get an empty registry and
the exclusivity tests would pass vacuously. The shared-cache in-memory form
fixes that but uses table-level locking that fails immediately with
`database table is locked` instead of honouring the busy timeout — different
behaviour under contention from the file-backed path real runs use. A
temporary file means tests exercise exactly the production code path,
including WAL and the busy timeout.

## Operations

| Operation | Behaviour |
|---|---|
| `acquire` | Grants a lease on a free path; records a denial otherwise. Re-acquisition by the current holder extends rather than conflicts. |
| `renew` | Extends a lease the caller still holds. An **expired** lease cannot be renewed. |
| `release` | Frees the path immediately. Idempotent (§42). |
| `check` | Read-only: the claim blocking a path right now, if any. |
| `may_write` | The C3 write gate. Read-only, so calling it more often cannot change the measurements. |
| `expire` | Sweeps lapsed claims, recording the transition. |

### Design decisions worth stating

**Denials are data, not exceptions.** §20 requires recording who was blocked,
by whom and why. Returning a `ClaimOutcome` keeps that record complete rather
than leaving each call site to decide what to log.

**Re-acquisition by the holder is granted.** An agent asking for a lease it
already owns is not a conflict; counting it as one would inflate the
blocked-write rate that measures enforcement cost.

**Claims are exclusive when held, not mandatory before every write.** A path
with no live holder is writable. This is the specific enforcement C3 defines;
requiring a claim for every write would impose a stricter regime than the
experiment asked for.

**`may_write` never mutates.** The gate is consulted constantly. If it
recorded denials itself, the denial count would depend on how often it was
called rather than on how much real contention occurred.

**Expiry is exclusive at the deadline.** A claim expiring exactly now is
already free, so lease-wait measurements are not off by one instant.

**`EXPIRED` and `RELEASED` stay distinct.** Both free the path, but a lease
that ran out is a coordination signal — the holder was too slow, or crashed —
while a release is orderly completion. Collapsing them would erase that
difference from the §21 measurements.

**Paths are normalized.** Separators are unified and Unicode is
NFC-normalized, so `src/a.py` and `src\a.py` are one resource. Without this
the invariant would silently not hold between agents on different platforms.

**Runs are namespaced.** Claims are scoped by `run_id`, so concurrent runs
sharing a database file cannot block one another — arms must not interfere
(§2).

## Crash recovery

An agent that dies holding a lease does not hold the path forever: the lease
lapses and another agent takes over
(`test_a_crashed_holder_is_taken_over_after_the_lease_lapses`). Correctness
does not depend on a sweep running — `check` and `may_write` evaluate expiry
directly — but `expire` persists the transition so expiries are countable in
the metrics.

An expired lease **cannot** be renewed. Allowing it would let a crashed agent
reclaim a path another agent had legitimately taken over.

## What a denied write guarantees

A denied write never modifies the artifact. Demonstrated on real files by
hashing the target before and after: the gate refuses, the write does not
happen, and the file is byte-identical
(`test_a_denied_write_leaves_the_file_byte_identical`).

Lease length and renewal are set by the caller, not read from a config
block: the experiment runner takes its duration from `RunConfig.lease_us`;
`causalmesh claims acquire --minutes N` and `LeaseKeeper(interval_s=...,
duration_us=...)` take theirs as arguments. (An earlier version of this page
showed a `lease:` block with `renewal_interval_seconds`; nothing ever read
it, so it has been removed rather than left to read like behaviour.)

## Fencing, renewal and multi-path acquire (built 2026-12-20)

- **Fencing tokens.** Every grant carries `Claim.fence`, strictly increasing
  per (run, path) across all grants, persisted with the claim. A writer
  passes its fence to `may_write(..., fence=N)`; a fence lower than the
  path's latest is refused ("the lease lapsed and was taken over"), so a
  paused holder that resumes after its lease was taken cannot overwrite the
  new holder's work. A database from before fencing is migrated in place
  (old claims carry fence 0).
- **Automatic renewal.** `causalmesh.claims.keeper.LeaseKeeper` renews a set
  of claims on a background thread and releases them on exit. A refused
  renewal (the lease already lapsed and was taken) is recorded in
  `keeper.lost` and not retried; the holder's next fenced write is refused.
- **All-or-nothing acquire.** `ClaimRegistry.acquire_many(paths=...)` checks
  and grants the whole set in one `BEGIN IMMEDIATE` transaction, in sorted
  order: of two agents that each want {X, Y}, exactly one gets both and the
  other holds neither. `causalmesh claims acquire A B C` uses it.
- **One key per file.** The registry strips a `path:` prefix and a leading
  `./`, so a lease the runner takes on `src/a.py` and the gate's question
  about `path:src/a.py` are the same key. Denials now record the bare path.

## Agents on several machines (built 2026-12-20)

`causalmesh serve --claims-db .causalmesh/claims.sqlite` serves the registry
at `/v1/claims` with the server's authentication: a token bound to an agent
takes, renews and releases leases only as that agent. Point every machine's
hook at it:

```yaml
enforcement:
  claims:
    url: https://coordinator.internal:8420   # the token comes from CAUSALMESH_CLAIMS_TOKEN
```

Expiry is judged on the coordinator's clock, so skewed client clocks do not
matter, and an unreachable coordinator refuses the write rather than
assuming the path is free. With accounts, each account names its own token
(`credentials.claims_token_env`), which `accounts exec` exports as
`CAUSALMESH_CLAIMS_TOKEN`. The coordinator is one process: not replicated.

## What this does not do

- **No queueing or fairness.** A denied agent is told who holds the path and
  until when; it is not placed in a queue. Lease-wait time is therefore a
  property of agent retry behaviour, and is measured rather than designed.
- **The fence is checked where a writer presents it.** The SDK and
  `may_write` take a fence; Claude Code's own `Write` tool carries none, so
  through the hook a lapsed holder is stopped by the live-holder check, not
  by its fence.
- **Handoff is still release-then-acquire.** `acquire_many` makes a set
  atomic; passing a held path directly to another agent is not one
  transaction.
- **No deadlock detection.** Leases expire, which bounds any wait, but a
  cyclic wait among agents is not detected as such.
