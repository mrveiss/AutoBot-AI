# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Drain background audit writes after every test body, before the leak guard looks (#23031).

``audit.emit`` returns before its write lands, by design. A test that exercises audited code
returns with that write still in flight, and the loop closes under it. The write is finished
here instead, through the one production flush, ``services.audit.audit.drain``.

``autobot-backend/conftest.py`` imports :func:`pytest_runtest_call` so pytest registers it.
It is the innermost wrapper (``trylast``), so it completes before the repo-wide guard in
``repo_tests/background_task_leak_guard.py`` takes its verdict.

The drain never raises into a test and runs even when the body raised. A cross-thread write still
unfinished after the drain deadline fails the test, because the guard cannot see it. Known residual: a loop
that is already closed (e.g. a TestClient used without ``with``) is skipped, so its audit tasks
die with that loop and stay visible to the guard.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import sys
import threading

import pytest

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


def _audit_loops() -> set[asyncio.AbstractEventLoop]:
    """Loops that own an in-flight audit write; empty when the body spawned none."""
    module = sys.modules.get("services.audit.audit")
    if module is None:
        return set()  # never imported, so no body can have spawned a write
    return module.pending_audit_loops()


def _owned_by_this_thread(loop: asyncio.AbstractEventLoop) -> bool:
    """True when *loop* runs on the calling thread, where waiting on it would deadlock."""
    return loop.is_running() and getattr(loop, "_thread_id", None) == threading.get_ident()


def _drain_loop(loop: asyncio.AbstractEventLoop) -> None:
    """Drain one loop; a closed loop or one this thread is running is skipped."""
    from services.audit import audit

    if loop.is_closed() or _owned_by_this_thread(loop):
        return
    if loop.is_running():  # a TestClient portal thread owns it
        wait = audit.AUDIT_DURABLE_TIMEOUT_SECONDS + 1
        try:
            asyncio.run_coroutine_threadsafe(audit.drain(), loop).result(timeout=wait)
        except concurrent.futures.TimeoutError:
            logger.warning("audit drain timed out after %.1fs; the guard reports what is left", wait)
    else:
        loop.run_until_complete(audit.drain())


def drain_audit_writes() -> None:
    """Finish the in-flight audit writes on the loops that own them; never raises."""
    try:
        for loop in _audit_loops():
            _drain_loop(loop)
    except Exception:  # noqa: BLE001 -- a drain failure must never replace the test's own outcome
        logger.warning("audit drain failed; the guard reports what is left", exc_info=True)


def _residual_cross_thread_writes() -> int:
    """Handed-over writes still unfinished after the drain; the leak guard only sees loop tasks, never these."""
    module = sys.modules.get("services.audit.audit")
    return 0 if module is None else module.pending_cross_thread_writes()


@pytest.hookimpl(wrapper=True, trylast=True)
def pytest_runtest_call(item):  # noqa: ANN001, ANN201
    try:
        result = yield
    except BaseException:
        drain_audit_writes()
        raise  # the test already failed; do not mask its own error with ours
    drain_audit_writes()
    if left := _residual_cross_thread_writes():
        pytest.fail(
            f"test left {left} cross-thread audit write(s) unfinished after the drain deadline; "
            "the leak guard cannot see them. Release what blocks the audit write.",
            pytrace=False,
        )
    return result
