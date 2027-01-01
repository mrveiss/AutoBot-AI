# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A retention run that ended in errors is a failed task, for every retention task (#22352, #23087)."""

import importlib
import pickle
from unittest.mock import patch

import pytest

from tasks.retention_failure import RetentionRunFailed

# (module, task, the function that does the run, a clean result)
TASKS = [
    ("tasks.chat_retention", "cleanup_expired_chats", "run_in_worker_loop", {"deleted_sessions": 4, "errors": 0}),
    ("tasks.file_retention", "cleanup_expired_files", "_cleanup_expired_files", {"deleted_files": 4, "errors": 0}),
    ("tasks.audit_log_retention", "cleanup_expired_audit_logs", "run_in_worker_loop", {"deleted_logs": 4, "errors": 0}),
    (
        "tasks.knowledge_retention",
        "cleanup_expired_kb_entries",
        "run_in_worker_loop",
        {"deleted_entries": 4, "skipped": 1, "errors": 0},
    ),
]
_IDS = [task for _, task, _, _ in TASKS]


def _run(module: str, task: str, runner: str, result: dict) -> dict:
    """Run the task's own body with *runner* answering *result*."""

    def _answer(work, *_args, **_kwargs) -> dict:
        if hasattr(work, "close"):
            work.close()  # the real coroutine is built but not awaited under this fake
        return result

    loaded = importlib.import_module(module)
    with patch.object(loaded, runner, side_effect=_answer):
        return getattr(loaded, task).run(30)


@pytest.mark.parametrize(("module", "task", "runner", "clean"), TASKS, ids=_IDS)
def test_a_run_with_errors_surfaces_as_a_failed_task(module: str, task: str, runner: str, clean: dict) -> None:
    partial = {**clean, "errors": 2}
    with pytest.raises(RetentionRunFailed) as caught:
        _run(module, task, runner, partial)
    assert caught.value.result == partial and "'errors': 2" in str(caught.value)


@pytest.mark.parametrize(("module", "task", "runner", "clean"), TASKS, ids=_IDS)
def test_a_clean_run_returns_its_result_unchanged(module: str, task: str, runner: str, clean: dict) -> None:
    assert _run(module, task, runner, clean) == clean


def test_the_failure_survives_a_pickle_round_trip() -> None:
    """Celery rebuilds the exception via ``cls(*args)``; ``.result`` must stay the counts dict."""
    result = {"deleted_entries": 3, "skipped": 1, "errors": 2}
    rebuilt = pickle.loads(pickle.dumps(RetentionRunFailed(result)))
    assert rebuilt.result == result and "'errors': 2" in str(rebuilt)
