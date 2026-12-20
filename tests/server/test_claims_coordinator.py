"""Backlog (i): one lease registry for agents on several machines, through `serve --claims-db`.

A real server on a socket and the `RemoteClaimRegistry` client, as two
machines would use them: one takes a lease, the other is refused, a
partitioned holder's stale fence is refused, and an unreachable coordinator
refuses rather than waving the write through.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")
import uvicorn
from fastapi.testclient import TestClient

from causalmesh import CausalMesh
from causalmesh.claims import ClaimRegistry
from causalmesh.claims.remote import RemoteClaimRegistry
from causalmesh.policy import Gate, Resource
from causalmesh.policy.contract import Contract
from causalmesh.server import create_app

pytestmark = pytest.mark.integration

CONTRACT = "version: 1\nroles:\n  - agent_id: alice\n  - agent_id: bob\npolicy:\n  arm: C3\n"
TOKENS = {"alice": "tok-alice-000000000000", "bob": "tok-bob-00000000000000"}


def _app(tmp_path: Path):
    (tmp_path / "causalmesh.yaml").write_text(CONTRACT, encoding="utf-8")
    mesh = CausalMesh(agent_id="alice", agents=["alice", "bob"], contract=Contract.find(tmp_path))
    registry = ClaimRegistry(tmp_path / "claims.sqlite")
    return create_app(mesh=mesh, agent_tokens=TOKENS, claims_registry=registry), registry


@pytest.fixture
def server(tmp_path: Path) -> Iterator[tuple[str, ClaimRegistry]]:
    app, registry = _app(tmp_path)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not srv.started and time.time() < deadline:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}", registry
    srv.should_exit = True
    thread.join(timeout=10)
    registry.close()


def _h(agent: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKENS[agent]}"}


def test_the_api_takes_leases_for_the_tokens_own_agent_only(tmp_path: Path) -> None:
    app, registry = _app(tmp_path)
    client = TestClient(app)
    taken = client.post("/v1/claims/acquire", json={"paths": ["a.py", "b.py"]}, headers=_h("alice"))
    assert taken.status_code == 200 and taken.json()["granted"]
    assert all(c["claim"]["fence"] >= 1 for c in taken.json()["claims"])
    impersonate = client.post(
        "/v1/claims/acquire", json={"agent_id": "alice", "paths": ["c.py"]}, headers=_h("bob")
    )
    assert impersonate.status_code == 403
    refused = client.post("/v1/claims/acquire", json={"paths": ["b.py"]}, headers=_h("bob"))
    assert refused.json()["granted"] is False
    assert client.post("/v1/claims/acquire", json={"paths": ["x"]}).status_code == 401
    listed = client.get("/v1/claims", headers=_h("bob")).json()["claims"]
    assert {c["path"] for c in listed} == {"a.py", "b.py"}
    registry.close()


def test_two_machines_share_one_registry_through_the_gate(
    server: tuple[str, ClaimRegistry],
) -> None:
    url, _ = server
    import httpx

    taken = httpx.post(
        f"{url}/v1/claims/acquire", json={"paths": ["shared.py"]}, headers=_h("alice")
    )
    assert taken.json()["granted"]
    contract = Contract.from_dict(
        {"version": 1, "roles": [{"agent_id": "alice"}, {"agent_id": "bob"}]}
    )
    bob_machine = RemoteClaimRegistry(url, token=TOKENS["bob"])
    gate = Gate(contract, run_id="shared", registry=bob_machine)  # type: ignore[arg-type]
    verdict = gate.check(agent_id="bob", resource=Resource.path("shared.py"), now_us=0)
    assert verdict.refused and verdict.rule == "claim" and "alice" in verdict.reason
    alice_machine = RemoteClaimRegistry(url, token=TOKENS["alice"])
    assert (
        Gate(contract, run_id="shared", registry=alice_machine)
        .check(  # type: ignore[arg-type]
            agent_id="alice", resource=Resource.path("shared.py"), now_us=0
        )
        .allowed
    )


def test_a_partitioned_holders_stale_fence_is_refused(server: tuple[str, ClaimRegistry]) -> None:
    url, registry = server
    import httpx

    first = httpx.post(
        f"{url}/v1/claims/acquire", json={"paths": ["p.py"], "minutes": 0.0001}, headers=_h("alice")
    ).json()
    old_fence = first["claims"][0]["claim"]["fence"]
    time.sleep(0.05)  # alice's lease lapses while she is partitioned
    httpx.post(f"{url}/v1/claims/acquire", json={"paths": ["p.py"]}, headers=_h("bob"))
    alice = RemoteClaimRegistry(url, token=TOKENS["alice"])
    stale = alice.may_write(path="p.py", agent_id="alice", fence=old_fence, record_denial=True)
    assert not stale.granted and ("stale" in stale.reason or "held by 'bob'" in stale.reason)
    assert len(registry.denials(run_id="shared")) == 1


def test_an_unreachable_coordinator_refuses(tmp_path: Path) -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    nobody = RemoteClaimRegistry(f"http://127.0.0.1:{port}", token="t", timeout_s=1)
    outcome = nobody.may_write(path="a.py", agent_id="bob")
    assert not outcome.granted and "could not be asked" in outcome.reason


def test_the_client_refuses_credentials_in_the_url() -> None:
    with pytest.raises(ValueError, match="CAUSALMESH_CLAIMS_TOKEN"):
        RemoteClaimRegistry("http://u:p@host", token="t")
