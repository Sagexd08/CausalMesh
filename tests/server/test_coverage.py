"""The deployment coverage inventory is authenticated and explicitly partial."""

from __future__ import annotations

from dataclasses import replace

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from causalmesh import CausalMesh, TaskMandate, Tool
from causalmesh.crypto.keys import KeyPair
from causalmesh.policy import Checkpoint, ScriptedHandler, SignedCheckpointHandler
from causalmesh.server import create_app

pytestmark = [pytest.mark.integration]

TOKEN = "coverage-token-000000000000"


def test_coverage_requires_authentication_when_auth_is_enabled(mesh):
    client = TestClient(create_app(mesh=mesh, api_tokens={TOKEN}))

    response = client.get("/v1/coverage")

    assert response.status_code == 401


def test_coverage_reports_current_deployment_and_explicit_limits(mesh):
    client = TestClient(create_app(mesh=mesh, api_tokens={TOKEN}))

    response = client.get("/v1/coverage", headers={"Authorization": f"Bearer {TOKEN}"})

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "partial"
    assert data["policy"] == {
        "contract_loaded": True,
        "contract_arm": "C3",
        "policy_enforcing": True,
        "policy_constraints_configured": True,
        "contract_constraints_configured": True,
        "policy_posture": "enforcing_with_constraints",
        "signed_mandate_enforced": False,
        "budget_rules_configured": False,
        "checkpoint_rules_configured": False,
        "checkpoint_mode": "no_rules",
        "checkpoint_handler_kind": "none",
        "authenticated_reviewer_attestations_enabled": False,
        "checkpoint_decisions_enforced": False,
        "checkpoint_approvals_can_execute": False,
        "exclusive_claim_registry_configured": False,
    }
    assert data["identity"] == {
        "mode": "caller_asserted",
        "agent_id": None,
        "runtime_instance_id": None,
        "runtime_instance_id_source": "unknown",
        "human_identity_verified": False,
    }
    assert data["integration"]["tool_execution_mediated"] is True
    assert {tool["name"] for tool in data["integration"]["registered_tools"]} == {
        "write_file",
        "async_write",
        "read_file",
    }
    assert all(
        set(tool)
        == {
            "name",
            "kind",
            "declared_mutating",
            "handler_behavior_verified",
            "resource_scope_declared",
            "resource_scope_mode",
        }
        for tool in data["integration"]["registered_tools"]
    )
    assert data["integration"]["mutating_tools_policy_gated"] == 2
    assert data["integration"]["explicitly_resource_scoped_mutating_tools"] == 2
    read_tool = next(
        tool for tool in data["integration"]["registered_tools"] if tool["name"] == "read_file"
    )
    assert read_tool["declared_mutating"] is False
    assert read_tool["handler_behavior_verified"] is False
    assert read_tool["resource_scope_declared"] is True
    assert read_tool["resource_scope_mode"] == "explicit"
    assert data["evidence"] == {
        "events_signed": True,
        "chain_persisted": False,
        "offline_export_supported": True,
        "external_anchor_configured": False,
    }
    assert len(data["known_uncovered"]) >= 3
    assert "arguments" not in response.text
    assert "allowed/" not in response.text


def test_coverage_distinguishes_bound_identity_mandate_and_durable_evidence(contract, tmp_path):
    issuer = KeyPair.derive(b"coverage-principal-seed-0000000000", "alice")
    mandate = TaskMandate.issue(
        signing_key=issuer,
        mandate_id="coverage-mandate",
        task_id="coverage-task",
        allowed_tools=frozenset({"write_file"}),
        allowed_paths=("private/source/",),
        expires_at_us=1_000_000,
    )
    mesh = CausalMesh(
        agent_id="test-agent",
        contract=contract,
        task_id="coverage-task",
        mandate=mandate,
        trusted_principals={"alice": issuer.public_key_hex},
        persist_to=tmp_path / "evidence",
        seed=b"coverage-mesh-seed-00000000000000",
    )
    mesh.register_tool(
        Tool(
            name="write_file",
            handler=lambda path: path,
            kind="filesystem",
            mutating=True,
            resource_args=["path"],
        )
    )
    client = TestClient(create_app(mesh=mesh, agent_tokens={"test-agent": TOKEN}))

    try:
        response = client.get("/v1/coverage", headers={"Authorization": f"Bearer {TOKEN}"})
    finally:
        mesh.close()

    assert response.status_code == 200
    data = response.json()
    assert data["policy"]["signed_mandate_enforced"] is True
    assert data["identity"] == {
        "mode": "token_bound_agent",
        "agent_id": "test-agent",
        "runtime_instance_id": None,
        "runtime_instance_id_source": "unknown",
        "human_identity_verified": False,
    }
    assert data["evidence"]["chain_persisted"] is True
    assert "private/source/" not in response.text


def test_coverage_reports_fail_closed_when_checkpoint_rules_have_no_handler(contract):
    checkpoint_contract = replace(contract, checkpoints=(Checkpoint(on="path", require="human"),))
    mesh = CausalMesh(
        agent_id="test-agent",
        contract=checkpoint_contract,
        seed=b"coverage-no-handler-seed-0000000000",
    )
    client = TestClient(create_app(mesh=mesh, api_tokens={TOKEN}))

    response = client.get("/v1/coverage", headers={"Authorization": f"Bearer {TOKEN}"})

    assert response.status_code == 200
    policy = response.json()["policy"]
    assert policy["checkpoint_rules_configured"] is True
    assert policy["checkpoint_mode"] == "auto_deny"
    assert policy["checkpoint_handler_kind"] == "auto_deny"
    assert policy["authenticated_reviewer_attestations_enabled"] is False
    assert policy["checkpoint_decisions_enforced"] is True
    assert policy["checkpoint_approvals_can_execute"] is False
    mesh.close()


def test_coverage_distinguishes_empty_enforcing_contract_from_restrictive_policy(contract):
    permissive_contract = replace(contract, roles=(), contested={}, budgets={}, checkpoints=())
    mesh = CausalMesh(
        agent_id="test-agent",
        contract=permissive_contract,
        seed=b"coverage-permissive-seed-00000000000",
    )
    client = TestClient(create_app(mesh=mesh, api_tokens={TOKEN}))

    response = client.get("/v1/coverage", headers={"Authorization": f"Bearer {TOKEN}"})

    assert response.status_code == 200
    policy = response.json()["policy"]
    assert policy["policy_enforcing"] is True
    assert policy["policy_constraints_configured"] is False
    assert policy["contract_constraints_configured"] is False
    assert policy["policy_posture"] == "enforcing_permissive"
    mesh.close()


def test_coverage_reports_signed_trusted_reviewer_handler(contract):
    checkpoint_contract = replace(contract, checkpoints=(Checkpoint(on="path", require="human"),))
    reviewer = KeyPair.derive(b"coverage-reviewer-seed-000000000000", "reviewer")
    handler = SignedCheckpointHandler(ScriptedHandler([True]), reviewer)
    mesh = CausalMesh(
        agent_id="test-agent",
        contract=checkpoint_contract,
        trusted_reviewers={"reviewer": reviewer.public_key_hex},
        checkpoint_handler=handler,
        seed=b"coverage-signed-handler-seed-0000000",
    )
    client = TestClient(create_app(mesh=mesh, api_tokens={TOKEN}))

    response = client.get("/v1/coverage", headers={"Authorization": f"Bearer {TOKEN}"})

    assert response.status_code == 200
    policy = response.json()["policy"]
    assert policy["checkpoint_rules_configured"] is True
    assert policy["checkpoint_mode"] == "handler_configured"
    assert policy["checkpoint_handler_kind"] == "signed"
    assert policy["authenticated_reviewer_attestations_enabled"] is True
    assert policy["checkpoint_decisions_enforced"] is True
    assert policy["checkpoint_approvals_can_execute"] is True
    mesh.close()


def test_coverage_marks_signed_checkpoints_observe_only(contract):
    checkpoint_contract = replace(
        contract, arm="C2", checkpoints=(Checkpoint(on="path", require="human"),)
    )
    reviewer = KeyPair.derive(b"coverage-observe-reviewer-seed-000", "reviewer")
    handler = SignedCheckpointHandler(ScriptedHandler([True]), reviewer)
    mesh = CausalMesh(
        agent_id="test-agent",
        contract=checkpoint_contract,
        trusted_reviewers={"reviewer": reviewer.public_key_hex},
        checkpoint_handler=handler,
        seed=b"coverage-observe-handler-seed-0000",
    )
    client = TestClient(create_app(mesh=mesh, api_tokens={TOKEN}))

    response = client.get("/v1/coverage", headers={"Authorization": f"Bearer {TOKEN}"})

    assert response.status_code == 200
    policy = response.json()["policy"]
    assert policy["authenticated_reviewer_attestations_enabled"] is True
    assert policy["checkpoint_decisions_enforced"] is False
    assert policy["checkpoint_approvals_can_execute"] is False
    mesh.close()


def test_coverage_identifies_development_mode_without_auth(mesh):
    client = TestClient(create_app(mesh=mesh, auth_disabled=True))

    response = client.get("/v1/coverage")

    assert response.status_code == 200
    assert response.json()["identity"]["mode"] == "development_no_auth"


def test_coverage_reports_configured_runtime_identity(mesh):
    client = TestClient(
        create_app(
            mesh=mesh,
            api_tokens={TOKEN},
            runtime_instance_id="build-agent-7",
        )
    )

    response = client.get("/v1/coverage", headers={"Authorization": f"Bearer {TOKEN}"})

    assert response.status_code == 200
    assert response.json()["identity"]["runtime_instance_id"] == "build-agent-7"
    assert response.json()["identity"]["runtime_instance_id_source"] == "operator_configured"


@pytest.mark.parametrize("runtime_id", [1, "bad\nidentity"])
def test_runtime_instance_id_rejects_unstructured_values(mesh, runtime_id):
    with pytest.raises(ValueError, match="runtime_instance_id"):
        create_app(mesh=mesh, api_tokens={TOKEN}, runtime_instance_id=runtime_id)


def test_coverage_names_read_only_and_unscoped_resource_bypasses(contract):
    mesh = CausalMesh(agent_id="test-agent", contract=contract)
    mesh.register_tool(Tool(name="opaque_write", handler=lambda: "done"))
    mesh.register_tool(
        Tool(
            name="read_file",
            handler=lambda path: path,
            mutating=False,
            resource_args=["path"],
        )
    )
    client = TestClient(create_app(mesh=mesh, api_tokens={TOKEN}))

    response = client.get("/v1/coverage", headers={"Authorization": f"Bearer {TOKEN}"})

    assert response.status_code == 200
    data = response.json()
    assert data["integration"]["mutating_tools_policy_gated"] == 1
    assert data["integration"]["explicitly_resource_scoped_mutating_tools"] == 0
    assert any(
        "Tools declared non-mutating bypass contract policy checks" in item
        for item in data["known_uncovered"]
    )
    assert any("deprecated path-only fallback" in item for item in data["known_uncovered"])
    opaque = next(
        tool for tool in data["integration"]["registered_tools"] if tool["name"] == "opaque_write"
    )
    assert opaque["resource_scope_declared"] is False
    assert opaque["resource_scope_mode"] == "legacy_path_fallback_possible"
    mesh.close()
