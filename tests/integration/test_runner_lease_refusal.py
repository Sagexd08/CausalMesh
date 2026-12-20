"""Backlog (f): a refused lease stops the run instead of being ignored.

The runner used to discard `ClaimOutcome`, so an agent whose lease was
refused (two roles owning one path) ran as though it were protected.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from causalmesh.tasks import RunConfig, TaskDefinition, execute_task

pytestmark = [pytest.mark.integration]

REPO = Path(__file__).resolve().parents[2]
TASK = REPO / "tasks" / "schema_handler_widen.yaml"


async def test_two_roles_owning_one_path_fail_the_run_with_the_reason(tmp_path: Path) -> None:
    task = TaskDefinition.from_yaml(TASK)
    first, second, *rest = task.roles
    shared = next(iter(sorted(first.owns)))
    overlapping = dataclasses.replace(second, owns=second.owns | {shared})
    broken = dataclasses.replace(task, roles=(first, overlapping, *rest))
    result = await execute_task(
        broken,
        RunConfig(
            experiment_id="exp_lease_refusal",
            run_id="run_C3",
            arm="C3",
            master_seed=b"causalmesh-lease-refusal-seed001",
        ),
        workspace_root=tmp_path,
        fixtures_root=REPO / "fixtures",
    )
    assert result.error is not None and "lease refused" in result.error
    assert second.agent_id in result.error
    assert not result.outcome.succeeded
