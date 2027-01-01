# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A forked Celery worker drops the async Redis pools it inherited (#10936).

The test needs the real ``celery_app``, which the conftest replaces (#7766), so it runs in a child interpreter.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap

from autobot_shared.paths import project_root
from testkit.isolated_child import isolated_child_env

#: Only the reset handler is sent the signal: the other receivers start a worker loop or file logging.
_SCRIPT = """
import os
import weakref
from pathlib import Path
from unittest.mock import patch

from testkit.isolated_child import DATA_DIR_ENV, redirect_child_data_roots

redirect_child_data_roots(Path(os.environ[DATA_DIR_ENV]))  # before any application module loads (#22259)

import celery_app as module
from celery import signals

handler = module._reset_async_redis_pools_on_worker_init
signal = signals.worker_process_init
live = [(key, ref() if isinstance(ref, weakref.ReferenceType) else ref) for key, ref in signal.receivers]
signal.receivers = [(key, fn) for key, fn in live if fn is handler]
signal.sender_receivers_cache.clear()

with patch("autobot_shared.redis_client.reset_async_redis_pools") as reset:
    signal.send(sender=None)
print("SENT", reset.call_count)

# Called directly: Signal.send would catch and log an exception the handler let out.
with patch("autobot_shared.redis_client.reset_async_redis_pools", side_effect=RuntimeError("simulated")) as reset:
    handler()
print("SURVIVED", reset.call_count)
"""


def test_the_worker_init_handler_resets_the_pools_and_survives_a_failing_reset(tmp_path):
    backend = project_root() / "autobot-backend"
    done = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(_SCRIPT)],
        cwd=tmp_path,
        env=isolated_child_env(tmp_path, [backend, project_root()]),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )

    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-4000:]
    lines = done.stdout.splitlines()
    assert "SENT 1" in lines, "the handler is not connected to worker_process_init, or does not reset the pools"
    assert "SURVIVED 1" in lines
