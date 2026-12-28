# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Failure path of the audit-drain hook, driven through a child pytest session (#23031).

The child installs a stand-in ``services.audit.audit`` so each test chooses the loop state, the drain
result and the residual write count, then reads the verdict and the failure text the hook produced.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent
_ROOT = _BACKEND.parent
_TIMEOUT = 120

_CONFTEST = f"""
import sys
sys.path[:0] = [{str(_BACKEND)!r}, {str(_ROOT)!r}]
from testkit.audit_drain import pytest_runtest_call  # noqa: F401
"""

_TESTS = """
import asyncio
import concurrent.futures
import sys
import types

import pytest


_LEAKED = []  # unfinished writes shared across the tests of one child session


def _leak(count):
    _LEAKED.extend(concurrent.futures.Future() for _ in range(count))


def _install(loop, left, drain_error=None):
    _leak(left)
    async def drain():
        if drain_error:
            raise drain_error

    audit = types.SimpleNamespace(
        AUDIT_DURABLE_TIMEOUT_SECONDS=1.0,
        drain=drain,
        pending_audit_loops=lambda: {loop},
        pending_cross_thread_write_futures=lambda: frozenset(f for f in _LEAKED if not f.done()),
    )
    pkg = types.ModuleType("services")
    sub = types.ModuleType("services.audit")
    sub.audit = audit
    pkg.audit = sub
    sys.modules.update({"services": pkg, "services.audit": sub, "services.audit.audit": audit})


def test_clean_drain_with_remaining_write():
    _install(asyncio.new_event_loop(), left=2)


def test_closed_loop_with_remaining_write():
    loop = asyncio.new_event_loop()
    loop.close()
    _install(loop, left=1)


def test_drain_error_with_remaining_write():
    _install(asyncio.new_event_loop(), left=3, drain_error=RuntimeError("store down"))


class BadRepr(Exception):
    def __repr__(self):
        raise ValueError("no repr")


def test_drain_error_with_unreprable_exception():
    _install(asyncio.new_event_loop(), left=1, drain_error=BadRepr())


def test_clean_drain_nothing_left():
    _install(asyncio.new_event_loop(), left=0)


def test_a_leaves_a_write_unfinished():
    _install(asyncio.new_event_loop(), left=1)


def test_b_creates_no_writes():
    pass
"""


def _run(tmp_path: Path, *names: str) -> tuple[int, str]:
    (tmp_path / "conftest.py").write_text(_CONFTEST, encoding="utf-8")
    (tmp_path / "test_drain_child.py").write_text(textwrap.dedent(_TESTS), encoding="utf-8")
    env = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--no-header",
            "-p",
            "no:cacheprovider",
            *[f"test_drain_child.py::{n}" for n in names],
        ],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=_TIMEOUT,
        check=False,
    )
    return done.returncode, done.stdout + done.stderr


def test_clean_drain_with_remaining_write_fails_naming_the_count(tmp_path):
    code, out = _run(tmp_path, "test_clean_drain_with_remaining_write")
    assert code != 0
    assert "left 2 cross-thread audit write(s) unfinished after a clean drain" in out


def test_skipped_drain_reports_the_loop_state(tmp_path):
    code, out = _run(tmp_path, "test_closed_loop_with_remaining_write")
    assert code != 0
    assert "left 1 cross-thread" in out and "the drain was skipped" in out
    assert "loop closed, skipped" in out


def test_errored_drain_reports_the_error(tmp_path):
    code, out = _run(tmp_path, "test_drain_error_with_remaining_write")
    assert code != 0
    assert "the drain errored" in out
    assert "loop idle, drain raised RuntimeError('store down')" in out
    assert "after a clean drain" not in out


def test_nothing_left_passes(tmp_path):
    code, out = _run(tmp_path, "test_clean_drain_nothing_left")
    assert code == 0, out


def test_a_leaked_write_fails_a_and_does_not_cascade_into_b(tmp_path):
    code, out = _run(tmp_path, "test_a_leaves_a_write_unfinished", "test_b_creates_no_writes")
    assert code != 0
    assert "1 failed, 1 passed" in out, out
    assert "left 1 cross-thread" in out


def test_a_raising_repr_does_not_escape_the_drain(tmp_path):
    code, out = _run(tmp_path, "test_drain_error_with_unreprable_exception")
    assert code != 0
    assert "drain raised BadRepr" in out
