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
"""

from __future__ import annotations

import asyncio

import pytest

from autobot_shared.async_compat import pending_background_tasks

_AUDIT_TASK_NAME = "audit"


def _audit_loops() -> set[asyncio.AbstractEventLoop]:
    """Loops that own an in-flight audit write; empty when the body spawned none."""
    return {t.get_loop() for t in pending_background_tasks() if t.get_name() == _AUDIT_TASK_NAME and not t.done()}


def drain_audit_writes() -> None:
    """Finish the in-flight audit writes on the loops that own them."""
    loops = _audit_loops()
    if not loops:
        return  # the audit module is never imported for a body that spawned no write
    from services.audit import audit

    for loop in loops:
        if loop.is_closed():
            continue
        if loop.is_running():  # a TestClient portal thread owns it
            wait = audit.AUDIT_DURABLE_TIMEOUT_SECONDS + 1
            asyncio.run_coroutine_threadsafe(audit.drain(), loop).result(timeout=wait)
        else:
            loop.run_until_complete(audit.drain())


@pytest.hookimpl(wrapper=True, trylast=True)
def pytest_runtest_call(item):  # noqa: ANN001, ANN201
    result = yield
    drain_audit_writes()
    return result
