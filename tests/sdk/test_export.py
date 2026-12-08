"""Export of an SDK session's evidence, checked by the real verifier.

``CausalMesh.export`` writes ``run.json`` and ``keyring.json``. Nothing here
calls a verification helper of the test's own: every check goes through
``causalmesh verify --run``, the command an auditor would run, because an
export that only the code that wrote it can read is not evidence.

The mutation checks are the point. The clean export passing proves little; a
tampered event, and a whole chain re-signed under a key the operator never
issued, each have to fail.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from causalmesh import CausalMesh, TaskMandate, Tool
from causalmesh.cli.main import app as cli_app
from causalmesh.crypto.chain import GENESIS_HASH, link_event
from causalmesh.crypto.keys import KeyPair, PublicKeyRing
from causalmesh.sdk.errors import ConfigurationError
from causalmesh.verifier.offline import parse_record, verify_chain
from causalmesh.verifier.result import FailureKind

pytestmark = pytest.mark.unit

SEED = b"export-seed-0000000000000000000a"
FOREIGN_SEED = b"export-seed-0000000000000000000b"

CONTRACT = """\
version: 1
agent:
  id: coding-agent
roles:
  - agent_id: coding-agent
    archetype: writer
    owns:
      - "src/"
  - agent_id: dba-agent
    archetype: writer
    owns:
      - "production/"
policy:
  arm: C3
"""

runner = CliRunner()


def _config(tmp_path: Path) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "causalmesh.yaml"
    path.write_text(CONTRACT, encoding="utf-8")
    return path


def _session(tmp_path: Path, *, seed: bytes = SEED, **kwargs: Any) -> CausalMesh:
    if kwargs.get("mandate") is not None:
        principal = kwargs["mandate"].principal_id
        kwargs.setdefault(
            "trusted_principals",
            {principal: KeyPair.derive(SEED, principal).public_key_hex},
        )
    mesh = CausalMesh.from_config(_config(tmp_path), seed=seed, **kwargs)
    mesh.register_tool(
        Tool(name="write_file", handler=lambda path, content="": "ok", resource_args=["path"])
    )
    return mesh


def _mandate(
    *,
    mandate_id: str,
    task_id: str,
    allowed_tools: frozenset[str],
    allowed_paths: tuple[str, ...],
    expires_at_us: int,
) -> TaskMandate:
    return TaskMandate.issue(
        signing_key=KeyPair.derive(SEED, "sohom"),
        mandate_id=mandate_id,
        task_id=task_id,
        allowed_tools=allowed_tools,
        allowed_paths=allowed_paths,
        expires_at_us=expires_at_us,
    )


def _calls(mesh: CausalMesh) -> None:
    """Two allowed calls and one refusal, so the chain holds both outcomes."""
    mesh.execute(tool="write_file", arguments={"path": "src/a.py"})
    mesh.execute(agent_id="dba-agent", tool="write_file", arguments={"path": "production/x.sql"})
    mesh.execute(tool="write_file", arguments={"path": "production/y.sql"})  # refused: not owned


def _verify(directory: Path) -> tuple[int, dict[str, Any]]:
    result = runner.invoke(cli_app, ["verify", "--run", str(directory), "--json"])
    return result.exit_code, json.loads(result.stdout)


def _run(directory: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((directory / "run.json").read_text(encoding="utf-8"))
    return loaded


def _write_run(directory: Path, artifact: dict[str, Any]) -> None:
    (directory / "run.json").write_text(json.dumps(artifact), encoding="utf-8")


def test_task_mandate_json_round_trips_with_exact_schema() -> None:
    mandate = _mandate(
        mandate_id="mandate-json",
        task_id="task-json",
        allowed_tools=frozenset({"write_file"}),
        allowed_paths=("src/",),
        expires_at_us=1234,
    )
    assert TaskMandate.from_dict(mandate.to_dict()) == mandate
    with pytest.raises(ValueError, match="exactly these fields"):
        TaskMandate.from_dict({**mandate.to_dict(), "unexpected": True})


class TestCleanExport:
    def test_task_mandate_allows_in_scope_action(self, tmp_path: Path) -> None:
        mesh = _session(
            tmp_path,
            task_id="review-pr-44",
            principal_id="sohom",
            mandate=_mandate(
                mandate_id="mandate-allowed",
                task_id="review-pr-44",
                allowed_tools=frozenset({"write_file"}),
                allowed_paths=("src/",),
                expires_at_us=3_000_000,
            ),
        )
        mesh.register_tool(
            Tool(name="write_file", handler=lambda path: path, resource_args=["path"])
        )
        result = mesh.execute(
            tool="write_file", arguments={"path": "src/module.py"}, now_us=1_000_000
        )
        assert result.allowed, result.describe()
        assert result.executed

    def test_task_mandate_denies_out_of_scope_action_and_records_scope(
        self, tmp_path: Path
    ) -> None:
        handler_calls: list[bool] = []
        mesh = _session(
            tmp_path,
            task_id="review-pr-43",
            principal_id="sohom",
            mandate=_mandate(
                mandate_id="mandate-43",
                task_id="review-pr-43",
                allowed_tools=frozenset({"write_file"}),
                allowed_paths=("src/",),
                expires_at_us=3_000_000,
            ),
        )
        mesh.register_tool(
            Tool(
                name="write_file",
                handler=lambda path, content="": handler_calls.append(True),
                resource_args=["path"],
            )
        )
        result = mesh.execute(
            tool="write_file", arguments={"path": "production/x.sql"}, now_us=1_000_000
        )
        assert result.denied
        assert result.rule == "mandate_resource"
        assert not handler_calls

        out = tmp_path / "mandate-export"
        mesh.export(out)
        event = _run(out)["chain"][0]["event"]
        assert event["payload"]["mandate"]["mandate_id"] == "mandate-43"
        assert event["payload"]["mandate"]["allowed_paths"] == ["src/"]
        assert event["payload"]["rule"] == "mandate_resource"
        assert event["payload"]["decision"]["allowed"] is False
        assert event["payload"]["decision"]["reason"]
        assert event["payload"]["policy_version"].startswith("sha256:")
        assert _verify(out)[0] == 0

    def test_task_mandate_expiry_applies_to_read_only_tools(self, tmp_path: Path) -> None:
        mesh = _session(
            tmp_path,
            task_id="review-pr-45",
            principal_id="sohom",
            mandate=_mandate(
                mandate_id="mandate-expired",
                task_id="review-pr-45",
                allowed_tools=frozenset({"read_file"}),
                allowed_paths=("src/",),
                expires_at_us=1_000_000,
            ),
        )
        called: list[bool] = []
        mesh.register_tool(
            Tool(
                name="read_file",
                handler=lambda path: called.append(True),
                mutating=False,
                resource_args=["path"],
            )
        )
        result = mesh.execute(tool="read_file", arguments={"path": "src/a.py"}, now_us=1_000_000)
        assert result.denied
        assert result.rule == "mandate_expired"
        assert not called

    @pytest.mark.asyncio
    async def test_task_mandate_denies_out_of_scope_async_action(self, tmp_path: Path) -> None:
        mesh = _session(
            tmp_path,
            task_id="review-pr-46",
            principal_id="sohom",
            mandate=_mandate(
                mandate_id="mandate-async",
                task_id="review-pr-46",
                allowed_tools=frozenset({"write_file"}),
                allowed_paths=("src/",),
                expires_at_us=3_000_000,
            ),
        )
        called: list[bool] = []

        async def write_file(path: str, content: str = "") -> None:
            called.append(True)

        mesh.register_tool(Tool(name="write_file", handler=write_file, resource_args=["path"]))
        result = await mesh.execute_async(
            tool="write_file", arguments={"path": "production/a.sql"}, now_us=1_000_000
        )
        assert result.denied
        assert result.rule == "mandate_resource"
        assert not called

    def test_task_authority_context_is_signed_and_offline_verifiable(self, tmp_path: Path) -> None:
        handler_calls: list[bool] = []
        mesh = _session(
            tmp_path,
            task_id="review-pr-42",
            mandate=_mandate(
                mandate_id="mandate-42",
                task_id="review-pr-42",
                allowed_tools=frozenset({"write_file"}),
                allowed_paths=("src/",),
                expires_at_us=3_000_000,
            ),
        )
        mesh.register_tool(
            Tool(
                name="write_file",
                handler=lambda path, content="": handler_calls.append(True),
                resource_args=["path"],
            )
        )
        result = mesh.execute(
            tool="write_file",
            arguments={"path": "production/x.sql"},
            annotations={"principal_id": "spoofed", "mandate_id": "spoofed"},
        )
        assert result.denied
        assert not handler_calls
        out = tmp_path / "context-export"
        mesh.export(out)

        event = _run(out)["chain"][0]["event"]
        assert event["identity"]["task_id"] == "review-pr-42"
        assert event["payload"]["principal_id"] == "sohom"
        assert event["payload"]["mandate_id"] == "mandate-42"
        assert event["payload"]["decision_id"] == event["event_id"]
        assert event["payload"]["decision"]["allowed"] is False
        assert event["payload"]["policy_version"].startswith("sha256:")
        code, report = _verify(out)
        assert code == 0, report

    def test_invalid_task_authority_identifiers_are_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigurationError, match="principal_id"):
            _session(tmp_path, principal_id="not an identifier")

    def test_unsigned_and_mismatched_mandates_are_rejected(self, tmp_path: Path) -> None:
        mandate = TaskMandate(
            mandate_id="mandate-context",
            allowed_tools=frozenset({"write_file"}),
            allowed_paths=("src/",),
            expires_at_us=3_000_000,
            principal_id="sohom",
            task_id="review-pr-47",
        )
        with pytest.raises(ConfigurationError, match="signature is invalid"):
            _session(tmp_path, task_id="review-pr-47", mandate=mandate)

        signed = _mandate(
            mandate_id="mandate-context",
            task_id="review-pr-47",
            allowed_tools=frozenset({"write_file"}),
            allowed_paths=("src/",),
            expires_at_us=3_000_000,
        )
        with pytest.raises(ConfigurationError, match="signature is invalid"):
            _session(
                tmp_path, task_id="review-pr-47", mandate=replace(signed, allowed_paths=("prod/",))
            )
        with pytest.raises(ConfigurationError, match="task_id must match"):
            _session(tmp_path, task_id="review-pr-48", mandate=signed)

    def test_unknown_principal_and_caller_assertions_are_rejected(self, tmp_path: Path) -> None:
        other = KeyPair.derive(SEED, "other")
        mandate = TaskMandate.issue(
            signing_key=other,
            mandate_id="mandate-other",
            task_id="review-pr-49",
            allowed_tools=frozenset({"write_file"}),
            allowed_paths=("src/",),
            expires_at_us=3_000_000,
        )
        with pytest.raises(ConfigurationError, match="not in trusted_principals"):
            _session(
                tmp_path,
                task_id="review-pr-49",
                mandate=mandate,
                trusted_principals={"sohom": KeyPair.derive(SEED, "sohom").public_key_hex},
            )
        with pytest.raises(ConfigurationError, match="require a signed mandate"):
            _session(tmp_path, principal_id="sohom", mandate_id="asserted")
        mesh = _session(tmp_path / "annotations")
        with pytest.raises(ConfigurationError, match="annotations require a signed mandate"):
            mesh.execute(
                tool="write_file",
                arguments={"path": "src/a.py"},
                annotations={"principal_id": "asserted"},
            )

    def test_a_clean_export_verifies_through_the_real_verifier(self, tmp_path: Path) -> None:
        mesh = _session(tmp_path)
        _calls(mesh)
        out = tmp_path / "export"
        paths = mesh.export(out)
        assert paths["run"] == out / "run.json"
        assert paths["keyring"] == out / "keyring.json"

        code, report = _verify(out)
        assert code == 0, report
        assert report["valid"] is True
        (entry,) = report["experiments"][out.name]
        assert entry["events"] == 3
        assert entry["arm"] == "C3"
        assert entry["keys"] == "keyring.json"
        assert entry["head_hash"] == _run(out)["head_hash"]

    def test_the_export_holds_the_refusal_as_well_as_the_successes(self, tmp_path: Path) -> None:
        mesh = _session(tmp_path)
        _calls(mesh)
        mesh.export(tmp_path / "e")
        types = [r["event"]["event_type"] for r in _run(tmp_path / "e")["chain"]]
        assert types == ["WRITE", "WRITE", "FAILURE"]

    def test_an_empty_session_is_not_reported_as_verified(self, tmp_path: Path) -> None:
        mesh = _session(tmp_path)
        mesh.export(tmp_path / "e")
        code, report = _verify(tmp_path / "e")
        assert code == 1
        assert report["valid"] is False

    def test_no_private_key_is_written(self, tmp_path: Path) -> None:
        """The seed derives every agent key, and the keyring is meant to be shared."""
        mesh = _session(tmp_path)
        _calls(mesh)
        mesh.export(tmp_path / "e")
        ring = json.loads((tmp_path / "e" / "keyring.json").read_text(encoding="utf-8"))
        assert sorted(ring) == ["coding-agent", "dba-agent"]

        from causalmesh.crypto.keys import KeyPair

        for agent, public_hex in ring.items():
            assert public_hex == KeyPair.derive(SEED, agent).public_key_hex
        private_hex = [
            KeyPair.derive(SEED, agent)._private_key.private_bytes_raw().hex() for agent in ring
        ]
        for name in ("run.json", "keyring.json"):
            text = (tmp_path / "e" / name).read_text(encoding="utf-8")
            assert SEED.decode() not in text
            assert all(secret not in text for secret in private_hex), name

    def test_an_export_is_written_once(self, tmp_path: Path) -> None:
        mesh = _session(tmp_path)
        _calls(mesh)
        mesh.export(tmp_path / "e")
        before = (tmp_path / "e" / "run.json").read_bytes()
        with pytest.raises(FileExistsError):
            mesh.export(tmp_path / "e")
        assert (tmp_path / "e" / "run.json").read_bytes() == before

    def test_a_foreign_keyring_in_the_target_is_not_overwritten(self, tmp_path: Path) -> None:
        out = tmp_path / "e"
        out.mkdir()
        (out / "keyring.json").write_text("{}", encoding="utf-8")
        mesh = _session(tmp_path)
        _calls(mesh)
        with pytest.raises(FileExistsError):
            mesh.export(out)
        assert not (out / "run.json").exists()


class TestTamperingIsCaught:
    @pytest.mark.parametrize("violation", ["tool", "path", "expiry"])
    def test_offline_verifier_rejects_signed_execution_outside_mandate(
        self, tmp_path: Path, violation: str
    ) -> None:
        mesh = _session(
            tmp_path,
            task_id="review-pr-51",
            mandate=_mandate(
                mandate_id="mandate-51",
                task_id="review-pr-51",
                allowed_tools=frozenset({"write_file"}),
                allowed_paths=("src/",),
                expires_at_us=3_000_000,
            ),
        )
        mesh.register_tool(
            Tool(name="write_file", handler=lambda path: "ok", resource_args=["path"])
        )
        mesh.execute(tool="write_file", arguments={"path": "src/a.py"}, now_us=1_000_000)
        event = parse_record(mesh.audit_events()[0]).event
        payload = dict(event.payload)
        paths = event.paths
        timestamp_us = event.timestamp_us
        if violation == "tool":
            payload["tool"] = "delete_file"
        elif violation == "path":
            paths = ("production/a.py",)
            if "resources" in payload:
                payload["resources"] = [
                    {
                        **payload["resources"][0],
                        "name": "production/a.py",
                        "identity": "path:production/a.py",
                    }
                ]
        else:
            timestamp_us = 3_000_000
        forged_action = replace(event, payload=payload, paths=paths, timestamp_us=timestamp_us)
        signed_action = link_event(
            forged_action, GENESIS_HASH, KeyPair.derive(SEED, "coding-agent")
        )

        result = verify_chain([signed_action.to_dict()], mesh.key_ring())
        assert result.count(FailureKind.MANDATE_SCOPE_VIOLATION) == 1
        assert result.count(FailureKind.CHAIN_BREAK) == 0

        out = tmp_path / violation
        mesh.export(out)
        artifact = _run(out)
        artifact["chain"] = [signed_action.to_dict()]
        artifact["head_hash"] = signed_action.chain_hash
        _write_run(out, artifact)
        code, report = _verify(out)
        assert code == 1
        (entry,) = report["experiments"][violation]
        assert entry["failures"][0]["kind"] == FailureKind.MANDATE_SCOPE_VIOLATION.value

    def test_offline_verifier_rejects_conflicting_decision_and_outcome(
        self, tmp_path: Path
    ) -> None:
        mesh = _session(
            tmp_path,
            task_id="review-pr-52",
            mandate=_mandate(
                mandate_id="mandate-52",
                task_id="review-pr-52",
                allowed_tools=frozenset({"write_file"}),
                allowed_paths=("src/",),
                expires_at_us=3_000_000,
            ),
        )
        mesh.execute(tool="write_file", arguments={"path": "src/a.py"}, now_us=1_000_000)
        event = parse_record(mesh.audit_events()[0]).event
        payload = dict(event.payload)
        payload["decision"] = {**payload["decision"], "allowed": False}
        altered = replace(event, payload=payload)
        signed = link_event(altered, GENESIS_HASH, KeyPair.derive(SEED, "coding-agent"))

        result = verify_chain([signed.to_dict()], mesh.key_ring())
        assert result.count(FailureKind.MANDATE_SCOPE_VIOLATION) == 1

    def test_offline_verifier_rejects_malformed_denial_evidence(self, tmp_path: Path) -> None:
        mesh = _session(
            tmp_path,
            task_id="review-pr-53",
            mandate=_mandate(
                mandate_id="mandate-53",
                task_id="review-pr-53",
                allowed_tools=frozenset({"write_file"}),
                allowed_paths=("src/",),
                expires_at_us=3_000_000,
            ),
        )
        denied = mesh.execute(
            tool="write_file", arguments={"path": "production/a.py"}, now_us=1_000_000
        )
        assert denied.denied
        event = parse_record(mesh.audit_events()[0]).event
        payload = {**event.payload, "resources": "malformed"}
        altered = replace(event, payload=payload)
        signed = link_event(altered, GENESIS_HASH, KeyPair.derive(SEED, "coding-agent"))

        result = verify_chain([signed.to_dict()], mesh.key_ring())
        assert result.count(FailureKind.MANDATE_SCOPE_VIOLATION) == 1

    def test_tampered_mandate_signature_fails_offline_verification(self, tmp_path: Path) -> None:
        mesh = _session(
            tmp_path,
            task_id="review-pr-50",
            mandate=_mandate(
                mandate_id="mandate-50",
                task_id="review-pr-50",
                allowed_tools=frozenset({"write_file"}),
                allowed_paths=("src/",),
                expires_at_us=3_000_000,
            ),
        )
        mesh.execute(tool="write_file", arguments={"path": "src/a.py"}, now_us=1_000_000)
        out = tmp_path / "mandate-tampered"
        mesh.export(out)
        artifact = _run(out)
        artifact["chain"][0]["event"]["payload"]["mandate"]["signature"] = "0" * 128
        _write_run(out, artifact)

        ring = PublicKeyRing.from_dict(
            json.loads((out / "keyring.json").read_text(encoding="utf-8"))
        )
        result = verify_chain(artifact["chain"], ring)
        assert result.count(FailureKind.MANDATE_INVALID) == 1

    def test_a_changed_event_fails(self, tmp_path: Path) -> None:
        mesh = _session(tmp_path)
        _calls(mesh)
        out = tmp_path / "e"
        mesh.export(out)
        artifact = _run(out)
        artifact["chain"][1]["event"]["payload"]["tool"] = "delete_everything"
        _write_run(out, artifact)

        code, report = _verify(out)
        assert code == 1
        assert report["valid"] is False
        assert report["verified"] == 0

    def test_a_dropped_event_fails(self, tmp_path: Path) -> None:
        mesh = _session(tmp_path)
        _calls(mesh)
        out = tmp_path / "e"
        mesh.export(out)
        artifact = _run(out)
        del artifact["chain"][1]
        _write_run(out, artifact)
        assert _verify(out)[0] == 1

    def test_the_envelope_is_outside_the_signature(self, tmp_path: Path) -> None:
        """Wall-clock values are editable by design, and verification says so by not caring."""
        mesh = _session(tmp_path)
        _calls(mesh)
        out = tmp_path / "e"
        mesh.export(out)
        artifact = _run(out)
        artifact["envelope"]["exported_at_us"] = 1
        artifact["envelope"]["wall_time_us_by_event"] = {}
        _write_run(out, artifact)
        assert _verify(out)[0] == 0

    def test_a_chain_resigned_with_a_foreign_key_fails_against_the_keyring(
        self, tmp_path: Path
    ) -> None:
        """The attack the embedded-key check cannot see.

        A second session with a different seed makes the same calls, so it
        produces the same events, correctly chained and signed, under keys
        the operator never issued. It verifies on its own terms.
        """
        genuine = _session(tmp_path / "a")
        _calls(genuine)
        out = tmp_path / "e"
        genuine.export(out)

        forger = _session(tmp_path / "b", seed=FOREIGN_SEED)
        _calls(forger)
        forged = tmp_path / "forged"
        forger.export(forged)
        assert _verify(forged)[0] == 0  # self-consistent: this is what the forger ships

        _write_run(out, _run(forged))  # the forged chain, beside the genuine keyring
        code, report = _verify(out)
        assert code == 1
        assert report["valid"] is False

    def test_without_a_keyring_the_same_forgery_passes(self, tmp_path: Path) -> None:
        """Pinned as a limitation, not a feature.

        With no ``keyring.json`` the verifier has only the keys the records
        carry, which a forger chooses. The keyring is what closes this, so
        an auditor who is given only ``run.json`` has a weaker check.
        """
        forger = _session(tmp_path / "b", seed=FOREIGN_SEED)
        _calls(forger)
        forged = tmp_path / "forged"
        forger.export(forged)
        (forged / "keyring.json").unlink()
        code, report = _verify(forged)
        assert code == 0
        (entry,) = report["experiments"][forged.name]
        assert entry["keys"] == "embedded"

    def test_a_keyring_missing_an_agent_fails(self, tmp_path: Path) -> None:
        mesh = _session(tmp_path)
        _calls(mesh)
        out = tmp_path / "e"
        mesh.export(out)
        ring = json.loads((out / "keyring.json").read_text(encoding="utf-8"))
        del ring["dba-agent"]
        (out / "keyring.json").write_text(json.dumps(ring), encoding="utf-8")
        assert _verify(out)[0] == 1

    @pytest.mark.parametrize("content", ["not json", "[]", '{"coding-agent": 5}'])
    def test_an_unusable_keyring_fails_instead_of_falling_back(
        self, tmp_path: Path, content: str
    ) -> None:
        mesh = _session(tmp_path)
        _calls(mesh)
        out = tmp_path / "e"
        mesh.export(out)
        (out / "keyring.json").write_text(content, encoding="utf-8")
        code, report = _verify(out)
        assert code == 1
        (entry,) = report["experiments"][out.name]
        assert "keyring.json" in entry["detail"]


class TestEnvelope:
    def test_the_wall_clock_is_in_the_envelope_and_not_in_the_chain(self, tmp_path: Path) -> None:
        mesh = _session(tmp_path)
        _calls(mesh)
        out = tmp_path / "e"
        mesh.export(out)
        artifact = _run(out)
        envelope = artifact["envelope"]
        assert envelope["clock"]["kind"] == "logical"

        wall = envelope["wall_time_us_by_event"]
        assert sorted(wall) == sorted(r["event"]["event_id"] for r in artifact["chain"])
        assert all(value > 1_600_000_000_000_000 for value in wall.values())
        assert envelope["exported_at_us"] > 1_600_000_000_000_000

        signed = [r["event"]["timestamp_us"] for r in artifact["chain"]]
        assert all(value < 1_000_000_000_000 for value in signed), signed

    def test_two_identical_sessions_export_the_same_chain(self, tmp_path: Path) -> None:
        a, b = _session(tmp_path / "a"), _session(tmp_path / "b")
        _calls(a)
        _calls(b)
        a.export(tmp_path / "ea")
        b.export(tmp_path / "eb")
        assert _run(tmp_path / "ea")["chain"] == _run(tmp_path / "eb")["chain"]
        assert _run(tmp_path / "ea")["head_hash"] == _run(tmp_path / "eb")["head_hash"]


class TestPersistTo:
    def test_the_chain_is_on_disk_before_any_export(self, tmp_path: Path) -> None:
        live = tmp_path / "live"
        mesh = _session(tmp_path, persist_to=live)
        _calls(mesh)
        lines = (live / "chain.jsonl").read_text(encoding="utf-8").splitlines()
        assert [json.loads(line) for line in lines] == mesh.audit_events()
        assert (live / "keyring.json").is_file()
        mesh.close()

    def test_export_into_the_persist_directory_verifies(self, tmp_path: Path) -> None:
        live = tmp_path / "live"
        mesh = _session(tmp_path, persist_to=live)
        _calls(mesh)
        mesh.export(live)
        mesh.close()
        code, report = _verify(live)
        assert code == 0, report

    def test_an_existing_chain_is_not_reopened(self, tmp_path: Path) -> None:
        live = tmp_path / "live"
        first = _session(tmp_path / "a", persist_to=live)
        _calls(first)
        first.close()
        with pytest.raises(ConfigurationError):
            _session(tmp_path / "b", persist_to=live)
