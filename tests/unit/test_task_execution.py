"""Tests for optional background-task execution guards."""

from __future__ import annotations

import pytest

from ark_mcp.tools._task_execution import persistence_requires_task
from tests.fixtures.fake_context import FakeContext


@pytest.mark.parametrize("task_id", [None, "", "task-123"])
@pytest.mark.parametrize("persist_output", [True, False])
def test_only_persistence_needs_a_nonempty_task_id(
    task_id: str | None, persist_output: bool
) -> None:
    """26ba57f, fca24e9. Polling is always allowed. Persistence requires a task ID."""
    result = persistence_requires_task(FakeContext(task_id=task_id), persist_output)
    if persist_output and not task_id:
        assert result is not None
        assert result.is_error is True
        assert "task-augmented execution" in str(result.content)
    else:
        assert result is None
