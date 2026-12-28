# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""When ``celery_app`` says that scheduled tasks are missing: at worker and Beat startup, never at import (#20891).

The backend imports the ``tasks`` package first, and that package imports ``celery_app`` before its own tasks exist.
A check at import therefore called every one of them missing, at every backend start. Both tests need the real
``celery_app``, which the conftest replaces (#7766), so they run in a child interpreter.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

from autobot_shared.paths import project_root
from testkit.isolated_child import isolated_child_env

_ALARM = "Beat-scheduled tasks are NOT registered"

#: Start of both scripts: write nothing into the repository, and keep every record the module logs.
_COLLECT = """
import logging
import os
from pathlib import Path

from testkit.isolated_child import DATA_DIR_ENV, redirect_child_data_roots

redirect_child_data_roots(Path(os.environ[DATA_DIR_ENV]))  # before any application module loads (#22259)

class _Collect(logging.Handler):
    lines = []

    def emit(self, record):
        self.lines.append(f"{record.levelname} {record.getMessage()}")

logging.getLogger().addHandler(_Collect())
"""

_IMPORT_TASKS_FIRST = """
from unittest.mock import patch

with patch("celery.loaders.base.BaseLoader.import_default_modules") as discovery:
    import tasks
    import celery_app as module
assert not discovery.called, "the check ran at import"

module.logger.addHandler(_Collect())
assert module.celery_app.conf.beat_schedule, "not the real celery_app"
assert "tasks.cleanup_expired_snapshots" in module.celery_app.tasks
"""

#: Only this module's receiver is sent the signal: the others reach for Redis or start file logging.
_SEND = """
import weakref

import celery_app as module
from celery import signals

module.logger.addHandler(_Collect())
module.celery_app.conf.beat_schedule["gap"] = {"task": "tasks.nobody_registers_this", "schedule": 60}
for name in ("beat_init", "worker_ready"):
    signal = getattr(signals, name)
    live = [(key, ref() if isinstance(ref, weakref.ReferenceType) else ref) for key, ref in signal.receivers]
    signal.receivers = [(key, fn) for key, fn in live if fn is module._assert_beat_tasks_registered]
    signal.sender_receivers_cache.clear()
    _Collect.lines.clear()
    signal.send(sender=None)
    found = {line for line in _Collect.lines if "NOT registered" in line}
    print(name, sorted(found))
"""


def _run(script: str, scratch: Path) -> str:
    backend = project_root() / "autobot-backend"
    done = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(script)],
        cwd=scratch,
        env=isolated_child_env(scratch, [backend, project_root()]),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-4000:]
    return done.stdout + done.stderr


def test_importing_the_tasks_before_celery_app_reports_nothing(tmp_path):
    """The backend's order. The import must not even run the check: it cannot know yet what is registered."""
    out = _run(_COLLECT + _IMPORT_TASKS_FIRST + 'print("CHECKED", _Collect.lines)', tmp_path)

    assert "CHECKED" in out
    assert _ALARM not in out


def test_a_scheduled_task_nobody_registers_is_reported_at_worker_and_beat_startup(tmp_path):
    """Through the signals themselves: a check that is no longer connected fails here."""
    out = _run(_COLLECT + _SEND, tmp_path)

    for name in ("beat_init", "worker_ready"):
        line = next(row for row in out.splitlines() if row.startswith(name))
        assert line.count("CRITICAL") == 1 and _ALARM in line, line
        assert "['tasks.nobody_registers_this']" in line, f"only the task that is really missing: {line}"
