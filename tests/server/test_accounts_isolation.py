"""`serve --accounts`: each agent's chat call uses its own account's key and limits.

Before this, one `--upstream-api-key` paid for every agent, so a teammate's
agents on the VPS spent the operator's account. These tests capture the
`Authorization` header the upstream would receive.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from causalmesh import CausalMesh
from causalmesh.accounts import AccountBook, UsageMeter
from causalmesh.policy.contract import Contract
from causalmesh.server import create_app

pytestmark = pytest.mark.unit

CONTRACT = """\
version: 1
roles:
  - agent_id: agent_a
    archetype: spender
    allow: [api.example.com]
  - agent_id: lead
    archetype: spender
    allow: [api.example.com]
  - agent_id: orphan
    archetype: spender
    allow: [api.example.com]
policy:
  arm: C3
"""

ACCOUNTS = {
    "version": 1,
    "accounts": [
        {"id": "sohom", "agents": ["agent_a"], "credentials": {"upstream_api_key_env": "T_SOHOM"}},
        {
            "id": "rohit",
            "agents": ["lead"],
            "credentials": {"upstream_api_key_env": "T_ROHIT"},
            "limits": {"requests_per_day": 2},
        },
    ],
}

TOKENS = {
    "agent_a": "tok-sohom-0000000000",
    "lead": "tok-rohit-0000000000",
    "orphan": "tok-orph-00000000000",
}


@pytest.fixture
def setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[TestClient, list[dict[str, str]], CausalMesh]:
    sent: list[dict[str, str]] = []

    def fake_forward(url: str, headers: dict[str, str], body: bytes) -> dict[str, Any]:
        sent.append(dict(headers))
        return {"id": "x", "usage": {"total_tokens": 10}}

    monkeypatch.setattr("causalmesh.server.app._forward", fake_forward)
    monkeypatch.setenv("T_SOHOM", "sohoms-key")
    monkeypatch.setenv("T_ROHIT", "rohits-key")
    (tmp_path / "causalmesh.yaml").write_text(CONTRACT, encoding="utf-8")
    mesh = CausalMesh(
        agent_id="agent_a", agents=["agent_a", "lead", "orphan"], contract=Contract.find(tmp_path)
    )
    app = create_app(
        mesh=mesh,
        agent_tokens=TOKENS,
        api_tokens={"operator-unbound-token-000"},
        upstream_base_url="http://api.example.com",
        accounts=AccountBook.from_dict(ACCOUNTS),
        usage=UsageMeter(),
    )
    return TestClient(app), sent, mesh


def _chat(client: TestClient, token: str, agent: str | None = None) -> Any:
    body: dict[str, Any] = {"model": "m"}
    if agent:
        body["causalmesh_agent"] = agent
    return client.post(
        "/v1/chat/completions", json=body, headers={"Authorization": f"Bearer {token}"}
    )


def test_each_agent_is_forwarded_with_its_own_accounts_key(setup: Any) -> None:
    client, sent, mesh = setup
    assert _chat(client, TOKENS["lead"]).status_code == 200
    assert _chat(client, TOKENS["agent_a"]).status_code == 200
    assert sent == [
        {"Content-Type": "application/json", "Authorization": "Bearer rohits-key"},
        {"Content-Type": "application/json", "Authorization": "Bearer sohoms-key"},
    ]
    accounts = [e["event"]["payload"].get("account_id") for e in mesh.audit_events()]
    assert accounts == ["rohit", "sohom"]


def test_a_teammate_cannot_name_the_operators_agent(setup: Any) -> None:
    client, sent, _ = setup
    assert _chat(client, TOKENS["lead"], agent="agent_a").status_code == 403
    assert sent == []


def test_an_unbound_token_cannot_spend_anyones_account(setup: Any) -> None:
    client, sent, mesh = setup
    response = _chat(client, "operator-unbound-token-000", agent="lead")
    assert response.status_code == 403
    assert response.json()["error"]["rule"] == "account-binding"
    assert sent == []
    assert mesh.audit_events()[-1]["event"]["payload"]["allowed"] is False


def test_an_agent_with_no_account_is_refused_not_given_one(setup: Any) -> None:
    client, sent, _ = setup
    response = _chat(client, TOKENS["orphan"])
    assert response.status_code == 403
    assert response.json()["error"]["rule"] == "account"
    assert sent == []


def test_a_missing_key_is_refused_not_replaced(setup: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    client, sent, _ = setup
    monkeypatch.delenv("T_ROHIT")
    response = _chat(client, TOKENS["lead"])
    assert response.status_code == 403
    assert response.json()["error"]["rule"] == "account-credential"
    assert sent == []


def test_one_accounts_limit_does_not_stop_the_other(setup: Any) -> None:
    client, sent, _ = setup
    assert _chat(client, TOKENS["lead"]).status_code == 200
    assert _chat(client, TOKENS["lead"]).status_code == 200
    limited = _chat(client, TOKENS["lead"])
    assert limited.status_code == 429
    assert limited.json()["error"]["rule"] == "account-limit"
    assert _chat(client, TOKENS["agent_a"]).status_code == 200
    assert [h["Authorization"] for h in sent] == [
        "Bearer rohits-key",
        "Bearer rohits-key",
        "Bearer sohoms-key",
    ]


def test_one_shared_key_contradicts_accounts(tmp_path: Path) -> None:
    (tmp_path / "causalmesh.yaml").write_text(CONTRACT, encoding="utf-8")
    mesh = CausalMesh(
        agent_id="agent_a", agents=["agent_a", "lead", "orphan"], contract=Contract.find(tmp_path)
    )
    with pytest.raises(ValueError, match="contradicts accounts"):
        create_app(
            mesh=mesh,
            auth_disabled=True,
            upstream_base_url="http://api.example.com",
            upstream_api_key="one-key-for-all",
            accounts=AccountBook.from_dict(ACCOUNTS),
        )
