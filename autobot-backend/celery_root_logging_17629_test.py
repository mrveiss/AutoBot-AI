# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Celery leaves the root logger to ``setup_logging()``, so the worker writes each record once (#17629).

The conftest replaces ``celery_app`` (#7766), so the real one is read in a child interpreter.
"""

from __future__ import annotations

import subprocess  # nosec B404  # runs this interpreter on a constant script
import sys

from autobot_shared.paths import project_root
from testkit.isolated_child import isolated_child_env

_PROBE = """
import os
from pathlib import Path

from testkit.isolated_child import DATA_DIR_ENV, redirect_child_data_roots

redirect_child_data_roots(Path(os.environ[DATA_DIR_ENV]))  # before any application module loads (#22259)

from celery_app import celery_app

assert celery_app.conf.beat_schedule, "not the real celery_app"
assert celery_app.conf.worker_hijack_root_logger is False, "its own root handler is a second writer"
assert celery_app.conf.worker_redirect_stdouts is False, "a stdout log line comes back as a WARNING"
"""


def test_celery_does_not_take_over_the_root_logger_or_stdout(tmp_path):
    result = subprocess.run(  # nosec B603  # fixed argv, no shell
        [sys.executable, "-c", _PROBE],
        cwd=tmp_path,
        env=isolated_child_env(tmp_path, [project_root() / "autobot-backend", project_root()]),
        capture_output=True,
        text=True,
        timeout=300,
    )

    assert result.returncode == 0, result.stderr[-4000:]
