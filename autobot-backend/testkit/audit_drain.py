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

:func:`drain_audit_writes` never raises and runs even when the body raised, but it reports how it
went (:class:`DrainOutcome`). The hook may still fail the test: a cross-thread write left after the
drain is invisible to the guard. After a clean drain that is a real leak; after a skipped, errored or
timed-out drain the failure names the loop state and the error instead, so a hanging store or a
starved portal loop is not mistaken for a leak. Known residual: a loop that is already closed (e.g. a
TestClient used without ``with``) is skipped, so its audit tasks die with that loop and stay visible
to the guard.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import enum
import sys
import threading
from dataclasses import dataclass, field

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


class DrainVerdict(enum.Enum):
    """How a drain went; only CLEAN means every owning loop finished its writes."""

    CLEAN = "clean"
    SKIPPED = "skipped"
    ERRORED = "errored"


@dataclass
class DrainOutcome:
    """Aggregate result of one :func:`drain_audit_writes`; ``causes`` name each loop state and error."""

    causes: list[str] = field(default_factory=list)
    errored: bool = False

    @property
    def status(self) -> DrainVerdict:
        if self.errored:
            return DrainVerdict.ERRORED
        return DrainVerdict.SKIPPED if self.causes else DrainVerdict.CLEAN

    def note(self, cause: str, *, error: bool = False) -> None:
        self.causes.append(cause)
        self.errored = self.errored or error


def _safe_repr(exc: BaseException) -> str:
    """``repr(exc)``, or the type name when the exception's own ``__repr__`` raises."""
    try:
        return repr(exc)
    except Exception:  # noqa: BLE001 -- describing a failure must not raise a second one
        return type(exc).__name__


def _loop_state(loop: asyncio.AbstractEventLoop) -> str:
    if loop.is_closed():
        return "closed"
    return "running" if loop.is_running() else "idle"


def _drain_loop(loop: asyncio.AbstractEventLoop, outcome: DrainOutcome) -> None:
    """Drain one loop, recording on *outcome* why a closed or this-thread-owned loop was skipped."""
    from services.audit import audit

    state = _loop_state(loop)
    if loop.is_closed() or _owned_by_this_thread(loop):
        outcome.note(f"loop {state}, skipped (closed or owned by this thread)")
    elif loop.is_running():  # a TestClient portal thread owns it
        wait = audit.AUDIT_DURABLE_TIMEOUT_SECONDS + 1
        try:
            asyncio.run_coroutine_threadsafe(audit.drain(), loop).result(timeout=wait)
        except concurrent.futures.TimeoutError:
            logger.warning("audit drain timed out after %.1fs; the hook reports what is left", wait)
            outcome.note(f"loop {state}, drain timed out after {wait:.1f}s", error=True)
    else:
        loop.run_until_complete(audit.drain())


def drain_audit_writes() -> DrainOutcome:
    """Finish the in-flight audit writes on the loops that own them; never raises, reports the outcome."""
    outcome = DrainOutcome()
    try:
        for loop in _audit_loops():
            try:
                _drain_loop(loop, outcome)
            except Exception as exc:  # noqa: BLE001 -- a drain failure must never replace the test's own outcome
                logger.warning("audit drain failed; the hook reports what is left", exc_info=True)
                outcome.note(f"loop {_loop_state(loop)}, drain raised {_safe_repr(exc)}", error=True)
    except Exception as exc:  # noqa: BLE001 -- same: listing the loops failed
        logger.warning("audit drain failed; the hook reports what is left", exc_info=True)
        outcome.note(f"could not list audit loops: {_safe_repr(exc)}", error=True)
    return outcome


def _pending_cross_thread_futures() -> frozenset:
    """Identities of the handed-over writes unfinished right now; the leak guard never sees these."""
    module = sys.modules.get("services.audit.audit")
    return frozenset() if module is None else module.pending_cross_thread_write_futures()


_DRAIN_PHRASE = {DrainVerdict.SKIPPED: "was skipped", DrainVerdict.ERRORED: "errored"}


def unfinished_message(left: int, outcome: DrainOutcome) -> str:
    """Failure text: a clean drain names the leak, any other names the loop state and error."""
    if outcome.status is DrainVerdict.CLEAN:
        return (
            f"test left {left} cross-thread audit write(s) unfinished after a clean drain; "
            "the leak guard cannot see them. Release what blocks the audit write."
        )
    return (
        f"test left {left} cross-thread audit write(s) unfinished and the drain "
        f"{_DRAIN_PHRASE[outcome.status]}: {'; '.join(outcome.causes)}. "
        "This is the drain's cause, not proof of a leak."
    )


@pytest.hookimpl(wrapper=True, trylast=True)
def pytest_runtest_call(item):  # noqa: ANN001, ANN201
    before = _pending_cross_thread_futures()  # an earlier test's unfinished write is its own failure, not ours
    try:
        result = yield
    except BaseException:
        drain_audit_writes()
        raise  # the test already failed; do not mask its own error with ours
    outcome = drain_audit_writes()
    if left := len(_pending_cross_thread_futures() - before):
        pytest.fail(unfinished_message(left, outcome), pytrace=False)
    return result
