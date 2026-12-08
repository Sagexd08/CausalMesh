"""`causalmesh serve` options that shape the process rather than the policy.

`uvicorn.run` is replaced by a recorder, so nothing listens: what is checked
is what the command *asks uvicorn to do*, and what it refuses to ask for.
"""

from __future__ import annotations

import secrets
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")
import uvicorn
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from causalmesh import TaskMandate, Tool
from causalmesh.cli.main import app
from causalmesh.crypto.keys import KeyPair
from tls_certs import make_cert

pytestmark = [pytest.mark.integration]

runner = CliRunner()

CONTRACT = "version: 1\nroles: []\npolicy:\n  arm: C3\nevidence:\n  sign: false\n"


class Recorder:
    def __init__(self) -> None:
        self.apps: list[Any] = []
        self.kwargs: list[dict[str, Any]] = []

    def __call__(self, application: Any, **kwargs: Any) -> None:
        self.apps.append(application)
        self.kwargs.append(kwargs)


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    rec = Recorder()
    monkeypatch.setattr(uvicorn, "run", rec)
    return rec


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "causalmesh.yaml").write_text(CONTRACT, encoding="utf-8")
    return tmp_path


def serve(root: Path, *args: str, env: dict[str, str] | None = None):
    return runner.invoke(
        app, ["serve", "--root", str(root), "--api-token", "t" * 20, *args], env=env
    )


class TestWorkers:
    @pytest.mark.parametrize("workers", ["0", "2", "8", "-1"])
    def test_more_than_one_worker_is_refused_with_the_reason(
        self, root: Path, recorder: Recorder, workers: str
    ) -> None:
        result = serve(root, "--workers", workers)
        assert result.exit_code == 2
        assert recorder.apps == [], "the server started with an unsupported worker count"
        assert "not supported" in result.output
        assert "evidence chain" in " ".join(result.output.split())

    def test_one_worker_is_fine(self, root: Path, recorder: Recorder) -> None:
        assert serve(root, "--workers", "1").exit_code == 0
        assert "workers" not in recorder.kwargs[0], "uvicorn must never be asked for workers"


class TestUvicornSettings:
    def test_defaults(self, root: Path, recorder: Recorder) -> None:
        assert serve(root).exit_code == 0
        kwargs = recorder.kwargs[0]
        assert kwargs["host"] == "127.0.0.1"
        assert kwargs["port"] == 8420
        assert kwargs["access_log"] is False, "uvicorn's access log would bypass ours"
        assert kwargs["timeout_keep_alive"] == 5
        assert kwargs["timeout_graceful_shutdown"] == 10
        assert "ssl_certfile" not in kwargs

    def test_timeouts_are_configurable(self, root: Path, recorder: Recorder) -> None:
        result = serve(root, "--timeout-keep-alive", "30", "--timeout-graceful-shutdown", "2")
        assert result.exit_code == 0
        assert recorder.kwargs[0]["timeout_keep_alive"] == 30
        assert recorder.kwargs[0]["timeout_graceful_shutdown"] == 2

    @pytest.mark.parametrize(
        "bad", [["--timeout-keep-alive", "0"], ["--timeout-graceful-shutdown", "0"]]
    )
    def test_a_zero_timeout_is_refused(
        self, root: Path, recorder: Recorder, bad: list[str]
    ) -> None:
        assert serve(root, *bad).exit_code == 2
        assert recorder.apps == []

    def test_an_unknown_log_level_is_refused(self, root: Path, recorder: Recorder) -> None:
        result = serve(root, "--log-level", "loud")
        assert result.exit_code == 2
        assert recorder.apps == []

    def test_port_and_host_can_come_from_the_environment(
        self, root: Path, recorder: Recorder
    ) -> None:
        result = serve(root, env={"CAUSALMESH_PORT": "9911", "CAUSALMESH_HOST": "127.0.0.1"})
        assert result.exit_code == 0, result.output
        assert recorder.kwargs[0]["port"] == 9911

    def test_the_flag_wins_over_the_environment(self, root: Path, recorder: Recorder) -> None:
        serve(root, "--port", "9922", env={"CAUSALMESH_PORT": "9911"})
        assert recorder.kwargs[0]["port"] == 9922

    def test_tls_is_passed_through_and_the_passphrase_is_not_in_argv(
        self, root: Path, recorder: Recorder
    ) -> None:
        passphrase = secrets.token_hex(8)
        cert, key = make_cert(root, password=passphrase.encode())
        result = serve(
            root,
            "--ssl-certfile",
            str(cert),
            "--ssl-keyfile",
            str(key),
            env={"CAUSALMESH_SSL_KEYFILE_PASSWORD": passphrase},
        )
        assert result.exit_code == 0, result.output
        kwargs = recorder.kwargs[0]
        assert kwargs["ssl_certfile"] == str(cert)
        assert kwargs["ssl_keyfile"] == str(key)
        assert kwargs["ssl_keyfile_password"] == passphrase
        assert passphrase not in result.output
        assert "https://" in result.output

    def test_there_is_no_command_line_option_for_the_passphrase(self) -> None:
        result = runner.invoke(app, ["serve", "--help"])
        assert "CAUSALMESH_SSL_KEYFILE_PASSWORD" in " ".join(result.output.split())
        assert "--ssl-keyfile-password" not in result.output

    def test_logging_is_restored_after_the_server_returns(
        self, root: Path, recorder: Recorder
    ) -> None:
        import logging

        logger = logging.getLogger("causalmesh")
        before = (list(logger.handlers), logger.level, logger.propagate)
        assert serve(root).exit_code == 0
        assert (list(logger.handlers), logger.level, logger.propagate) == before


class TestDefaultAgentFromTheContract:
    def test_agent_id_in_the_contract_is_the_servers_default_agent(
        self, root: Path, recorder: Recorder
    ) -> None:
        (root / "causalmesh.yaml").write_text(
            "version: 1\nagent:\n  id: coder\nroles:\n  - agent_id: coder\n    owns: [src/]\n"
            "policy:\n  arm: C3\nevidence:\n  sign: false\n",
            encoding="utf-8",
        )
        assert serve(root).exit_code == 0
        assert recorder.apps[0].state.mesh.agent_id == "coder"

    def test_without_it_the_default_is_unchanged(self, root: Path, recorder: Recorder) -> None:
        assert serve(root).exit_code == 0
        assert recorder.apps[0].state.mesh.agent_id == "agent"


class TestOutputIsAscii:
    def test_the_startup_banner_is_ascii(self, root: Path, recorder: Recorder) -> None:
        result = serve(root, "--host", "0.0.0.0")
        assert result.exit_code == 0
        result.output.encode("ascii")  # a cp1252 console must not raise mid-render


def test_the_recorded_app_answers_readiness(root: Path, recorder: Recorder) -> None:
    assert serve(root).exit_code == 0
    assert TestClient(recorder.apps[0]).get("/readyz").json() == {"status": "ready"}


def test_serve_refuses_to_reuse_an_evidence_directory(root: Path, recorder: Recorder) -> None:
    evidence = root / "existing-run"
    evidence.mkdir()
    (evidence / "run.json").write_text("preserve", encoding="utf-8")

    result = serve(root, "--evidence-dir", str(evidence))

    assert result.exit_code == 2
    assert recorder.apps == []
    assert (evidence / "run.json").read_text(encoding="utf-8") == "preserve"


def test_signed_mandate_and_durable_run_are_available_from_serve(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    issuer = KeyPair.derive(b"serve-mandate-seed-0123456789", "alice")
    mandate = TaskMandate.issue(
        signing_key=issuer,
        mandate_id="mandate-1",
        task_id="task-1",
        allowed_tools=frozenset({"write_file"}),
        allowed_paths=("src/",),
        expires_at_us=10**18,
    )
    mandate_path = root / "mandate.json"
    mandate_path.write_text(json.dumps(mandate.to_dict()), encoding="utf-8")
    trusted = root / "trusted"
    trusted.mkdir()
    (trusted / "alice.pub").write_text(issuer.public_key_hex, encoding="ascii")
    evidence, public_keys = root / "evidence", root / "public-keys"
    handlers: list[str] = []

    def run(application: Any, **_: Any) -> None:
        mesh = application.state.mesh
        mesh.register_tool(
            Tool(
                name="write_file",
                handler=lambda path: handlers.append(path) or "written",
                kind="filesystem",
                mutating=True,
                resource_args=["path"],
            )
        )
        response = TestClient(application).post(
            "/v1/tools/write_file/execute",
            headers={"Authorization": "Bearer " + "t" * 20},
            json={"agent_id": "agent", "arguments": {"path": "src/a.py"}},
        )
        assert response.status_code == 200, response.text
        denied = TestClient(application).post(
            "/v1/tools/write_file/execute",
            headers={"Authorization": "Bearer " + "t" * 20},
            json={"agent_id": "agent", "arguments": {"path": "production/a.py"}},
        )
        assert denied.status_code == 403
        assert handlers == ["src/a.py"]

    monkeypatch.setattr(uvicorn, "run", run)

    result = serve(
        root,
        "--mandate",
        str(mandate_path),
        "--runtime-instance-id",
        "agent-host-1",
        "--trusted-principals",
        str(trusted),
        "--evidence-dir",
        str(evidence),
        "--public-keys-dir",
        str(public_keys),
    )

    assert result.exit_code == 0, result.output
    assert (evidence / "chain.jsonl").is_file()
    assert (evidence / "run.json").is_file()
    assert (public_keys / "principal__alice.pub").is_file()
    artifact = json.loads((evidence / "run.json").read_text(encoding="utf-8"))
    event = artifact["chain"][0]["event"]
    payload = event["payload"]
    assert event["identity"]["task_id"] == "task-1"
    assert payload["mandate"]["mandate_id"] == "mandate-1"
    assert artifact["chain"][1]["event"]["payload"]["rule"] == "mandate_resource"
    assert artifact["chain"][1]["event"]["payload"]["runtime_instance_id"] == "agent-host-1"
    verified = runner.invoke(app, ["verify", "--run", str(evidence), "--keys", str(public_keys)])
    assert verified.exit_code == 0, verified.output


def test_checkpoint_prompt_requires_a_complete_trusted_reviewer_setup(
    root: Path, recorder: Recorder
) -> None:
    (root / "causalmesh.yaml").write_text(
        "version: 1\nroles: []\npolicy:\n  arm: C3\n  checkpoints:\n"
        "    - on: path\n      require: human\nevidence:\n  sign: false\n",
        encoding="utf-8",
    )
    result = serve(root, "--checkpoint-prompt")
    assert result.exit_code == 2
    assert recorder.apps == []
    assert "--reviewer-id" in result.output


def test_checkpoint_prompt_recognizes_async_callable_objects() -> None:
    from causalmesh.gateway.tool import is_async_callable

    async def async_function() -> None:
        pass

    class AsyncCallable:
        async def __call__(self) -> None:
            pass

    assert is_async_callable(async_function)
    assert is_async_callable(AsyncCallable())
    assert not is_async_callable(lambda: None)


def test_checkpoint_reviewer_seed_must_be_outside_public_key_export_directory(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from causalmesh.cli import commands_serve

    (root / "causalmesh.yaml").write_text(
        "version: 1\nroles: []\npolicy:\n  arm: C3\n  checkpoints:\n"
        "    - on: path\n      require: human\nevidence:\n  sign: false\n",
        encoding="utf-8",
    )
    export_dir = root / "public-keys"
    export_dir.mkdir()
    seed_path = export_dir / "reviewer.seed"
    seed_path.write_bytes(bytes(range(32)))
    monkeypatch.setattr(commands_serve, "_stdin_is_tty", lambda: True)

    result = serve(
        root,
        "--checkpoint-prompt",
        "--reviewer-id",
        "reviewer",
        "--reviewer-key",
        str(seed_path),
        "--trusted-reviewers",
        str(root / "reviewers"),
        "--public-keys-dir",
        str(export_dir),
    )

    assert result.exit_code == 2
    assert "--reviewer-key must be outside --public-keys-dir" in result.output


def test_checkpoint_prompt_signs_action_bound_human_approval_and_exports_trust(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from causalmesh.cli import commands_serve
    from causalmesh.policy import terminal_handler

    (root / "causalmesh.yaml").write_text(
        "version: 1\nroles:\n  - agent_id: agent\n    owns: [src/]\n"
        "policy:\n  arm: C3\n  checkpoints:\n    - on: path\n      require: human\n"
        "evidence:\n  sign: false\n",
        encoding="utf-8",
    )
    reviewer_seed = bytes(range(32))
    seed_path = root / "reviewer.seed"
    seed_path.write_bytes(reviewer_seed)
    reviewer = KeyPair.from_seed_file(seed_path, actor_id="reviewer")
    reviewer_ring = root / "reviewers"
    reviewer_ring.mkdir()
    (reviewer_ring / "reviewer.pub").write_text(reviewer.public_key_hex, encoding="ascii")
    monkeypatch.setattr(commands_serve, "_stdin_is_tty", lambda: True)
    monkeypatch.setattr(terminal_handler, "_is_tty", lambda _: True)
    evidence, public_keys = root / "evidence", root / "public-keys"

    def run(application: Any, **_: Any) -> None:
        mesh = application.state.mesh
        mesh.register_tool(
            Tool(
                name="write_file",
                handler=lambda path: "ok",
                kind="filesystem",
                mutating=True,
                resource_args=["path"],
            )
        )
        response = TestClient(application).post(
            "/v1/tools/write_file/execute",
            headers={"Authorization": "Bearer " + "t" * 20},
            json={"agent_id": "agent", "arguments": {"path": "src/a.py"}},
        )
        assert response.status_code == 200, response.text

    monkeypatch.setattr(uvicorn, "run", run)
    result = runner.invoke(
        app,
        [
            "serve",
            "--root",
            str(root),
            "--api-token",
            "t" * 20,
            "--checkpoint-prompt",
            "--reviewer-id",
            "reviewer",
            "--reviewer-key",
            str(seed_path),
            "--trusted-reviewers",
            str(reviewer_ring),
            "--evidence-dir",
            str(evidence),
            "--public-keys-dir",
            str(public_keys),
        ],
        input="yes\n",
    )
    assert result.exit_code == 0, result.output
    artifact = json.loads((evidence / "run.json").read_text(encoding="utf-8"))
    payload = next(
        entry["event"]["payload"]
        for entry in artifact["chain"]
        if entry["event"]["payload"].get("checkpoint_decisions")
    )
    decision = payload["checkpoint_decisions"][0]
    assert decision["approved"] and decision["authenticated"]
    assert decision["attestation"]["reviewer_id"] == "reviewer"
    statement = decision["attestation"]["statement"]
    assert statement["tool"] == "write_file"
    assert statement["resource"]["identity"] == "path:src/a.py"
    assert (public_keys / "reviewer__reviewer.pub").is_file()
    for field in ("principal", "task/run", "mandate", "tool", "target", "policy", "reason"):
        assert field in result.output
