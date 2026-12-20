"""Backlog (c), (d), (e) and the one-key-per-file fix for the claim registry."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from causalmesh.claims import ClaimRegistry, LeaseKeeper

pytestmark = pytest.mark.unit
RUN = "r"


def _acq(reg: ClaimRegistry, cid: str, agent: str, path: str, now: int, dur: int = 100):
    return reg.acquire(
        claim_id=cid, path=path, agent_id=agent, run_id=RUN, now_us=now, duration_us=dur
    )


class TestFencing:
    def test_fences_increase_per_path_across_grants(self, tmp_path: Path) -> None:
        reg = ClaimRegistry(tmp_path / "c.db")
        a = _acq(reg, "a", "alice", "x.py", 0)
        b = _acq(reg, "b", "bob", "x.py", 200)  # alice's lapsed
        other = _acq(reg, "c", "bob", "y.py", 200)
        assert a.claim and b.claim and other.claim
        assert (a.claim.fence, b.claim.fence, other.claim.fence) == (1, 2, 1)
        reg.close()

    def test_a_lapsed_holders_stale_fence_is_refused(self, tmp_path: Path) -> None:
        reg = ClaimRegistry(tmp_path / "c.db")
        a = _acq(reg, "a", "alice", "x.py", 0)
        b = _acq(reg, "b", "bob", "x.py", 200)
        assert a.claim and b.claim
        # Bob releases; the path is free, but alice's old fence is still stale.
        reg.release(claim_id="b", agent_id="bob", now_us=250)
        stale = reg.may_write(
            path="x.py", agent_id="alice", run_id=RUN, now_us=300, fence=a.claim.fence
        )
        assert not stale.granted and "stale" in stale.reason
        fresh = reg.may_write(
            path="x.py", agent_id="bob", run_id=RUN, now_us=300, fence=b.claim.fence
        )
        assert fresh.granted
        reg.close()

    def test_an_old_database_is_migrated(self, tmp_path: Path) -> None:
        db = tmp_path / "old.db"
        con = sqlite3.connect(db)
        con.executescript(
            "CREATE TABLE claims (claim_id TEXT PRIMARY KEY, path TEXT NOT NULL, agent_id TEXT NOT NULL,"
            " run_id TEXT NOT NULL, issued_at_us INTEGER NOT NULL, expires_at_us INTEGER NOT NULL,"
            " renewed_at_us INTEGER, released_at_us INTEGER, status TEXT NOT NULL,"
            " renewals INTEGER NOT NULL DEFAULT 0);"
            "INSERT INTO claims VALUES ('old','x.py','alice','r',0,10,NULL,NULL,'active',0);"
        )
        con.close()
        reg = ClaimRegistry(db)
        new = _acq(reg, "n", "bob", "x.py", 50)
        assert new.claim and new.claim.fence == 1
        reg.close()


class TestOneKeyPerFile:
    def test_prefixed_and_bare_spellings_are_one_lease(self, tmp_path: Path) -> None:
        reg = ClaimRegistry(tmp_path / "c.db")
        _acq(reg, "a", "alice", "src/a.py", 0)
        for spelling in ("path:src/a.py", "./src/a.py", "src\\a.py"):
            assert not reg.may_write(path=spelling, agent_id="bob", run_id=RUN, now_us=1).granted
        reg.close()


class TestAcquireMany:
    def test_all_or_nothing(self, tmp_path: Path) -> None:
        reg = ClaimRegistry(tmp_path / "c.db")
        _acq(reg, "y", "alice", "y.py", 0)
        outcomes = reg.acquire_many(
            claim_prefix="bob",
            paths=["x.py", "y.py"],
            agent_id="bob",
            run_id=RUN,
            now_us=1,
            duration_us=100,
        )
        assert not any(o.granted for o in outcomes)
        assert reg.check(path="x.py", run_id=RUN, now_us=1) is None  # nothing half-taken
        assert [d["path"] for d in reg.denials(run_id=RUN)] == ["y.py"]
        reg.close()

    def test_opposite_orders_across_processes_one_winner(self, tmp_path: Path) -> None:
        db = tmp_path / "c.db"
        ClaimRegistry(db).close()
        script = textwrap.dedent(
            f"""
            import sys
            sys.path.insert(0, {str(Path(__file__).resolve().parents[2] / "src")!r})
            from causalmesh.claims import ClaimRegistry
            reg = ClaimRegistry({str(db)!r})
            agent, paths = sys.argv[1], sys.argv[2].split(",")
            out = reg.acquire_many(claim_prefix=agent, paths=paths, agent_id=agent, run_id="r",
                                   now_us=1, duration_us=10**9)
            print(sum(o.granted for o in out))
            """
        )
        procs = [
            subprocess.Popen(
                [sys.executable, "-c", script, agent, paths], stdout=subprocess.PIPE, text=True
            )
            for agent, paths in (("alice", "x.py,y.py"), ("bob", "y.py,x.py"))
        ]
        counts = sorted(int(p.communicate(timeout=60)[0].strip()) for p in procs)
        assert counts == [0, 2]


class TestLeaseKeeper:
    def test_a_working_holder_keeps_the_path(self, tmp_path: Path) -> None:
        reg = ClaimRegistry(tmp_path / "c.db")
        clock = [0]
        claim = _acq(reg, "a", "alice", "x.py", 0, dur=1_000).claim
        assert claim is not None
        keeper = LeaseKeeper(
            reg, [claim], interval_s=0.0005, duration_us=1_000, clock_us=lambda: clock[0]
        )
        with keeper:
            for t in range(0, 3_000, 250):  # three lease lengths of work
                clock[0] = t
                keeper.renew_once()
                assert not reg.may_write(path="x.py", agent_id="bob", run_id=RUN, now_us=t).granted
        clock[0] = 3_100
        assert reg.may_write(
            path="x.py", agent_id="bob", run_id=RUN, now_us=3_100
        ).granted  # released
        reg.close()

    def test_a_lost_lease_is_reported_not_retried(self, tmp_path: Path) -> None:
        reg = ClaimRegistry(tmp_path / "c.db")
        claim = _acq(reg, "a", "alice", "x.py", 0, dur=1_000).claim
        assert claim is not None
        _acq(reg, "b", "bob", "x.py", 2_000)
        keeper = LeaseKeeper(
            reg, [claim], interval_s=0.0005, duration_us=1_000, clock_us=lambda: 2_500
        )
        keeper.renew_once()
        assert "a" in keeper.lost
        reg.close()

    def test_the_thread_renews_on_its_own(self, tmp_path: Path) -> None:
        reg = ClaimRegistry(tmp_path / "c.db")
        claim = _acq(reg, "a", "alice", "x.py", time.time_ns() // 1000, dur=10_000_000).claim
        assert claim is not None
        with LeaseKeeper(reg, [claim], interval_s=0.02, duration_us=10_000_000) as keeper:
            time.sleep(0.15)
        assert keeper.renewals >= 2
        reg.close()

    def test_lease_must_outlast_interval(self, tmp_path: Path) -> None:
        reg = ClaimRegistry(tmp_path / "c.db")
        with pytest.raises(ValueError, match="outlast"):
            LeaseKeeper(reg, [], interval_s=1, duration_us=500_000)
        reg.close()
