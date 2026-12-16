# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No workspace holder, heartbeat or shell record of one test outlives it (#23221).

``session_workspace`` and ``workspace_fence`` keep module-level registries, and a heartbeat is a task on the loop of
the test that started it. Every test that reaches ``conversation_workspace`` or ``shell_in_workspace`` (the agent
terminal's, the overseer's) starts and ends with all of them empty. The modules are only touched when something
already imported them: a test that never loaded them has nothing registered.
"""

import asyncio
import sys

import pytest
import pytest_asyncio

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

_SESSION_WORKSPACE = "services.agent_terminal.session_workspace"
_WORKSPACE_FENCE = "services.agent_terminal.workspace_fence"
_SESSION_REGISTRIES = (
    "_holders",
    "_generations",
    "_pending_release",
    "_pending_unscoped",
    "_heartbeats",
    "_retries",
    "_unscoped_retries",
)
_FENCE_REGISTRIES = ("_shells", "_runs")


def _clear(module_name: str, registries: tuple) -> None:
    module = sys.modules.get(module_name)
    for name in registries if module else ():
        getattr(module, name).clear()


def _beats() -> list:
    module = sys.modules.get(_SESSION_WORKSPACE)
    if module is None:
        return []
    return [*module._heartbeats.values(), *module._retries.values(), *module._unscoped_retries.values()]


def clear_registries() -> None:
    """Empty every registry of the modules that are loaded."""
    _clear(_SESSION_WORKSPACE, _SESSION_REGISTRIES)
    _clear(_WORKSPACE_FENCE, _FENCE_REGISTRIES)


async def stop_beats() -> None:
    """Cancel and await the beats a test left: a beat is a task on that test's loop, pending when the loop closes."""
    beats = _beats()  # nothing to await unless the module is loaded and has beats
    for beat in beats:
        beat.cancel()
    try:
        await asyncio.gather(*beats, return_exceptions=True)
    except (RuntimeError, ValueError) as e:  # a beat of another test's loop cannot be awaited on this one
        logger.warning("Could not await a workspace beat of another event loop: %s", e)


def fail_on_left_beats() -> None:
    """Fail if a lease heartbeat is still running: its test left it, and its loop is gone by the time the test ends."""
    left = [beat for beat in _beats() if not beat.done()]
    if left:
        pytest.fail(
            f"{len(left)} workspace heartbeat task(s) left running by this test. Add "
            "`from testkit.workspace_registries import stop_workspace_beats  # noqa: F401 -- autouse` "
            "to the conftest.py of the directory this test is in (it awaits the beats before the loop closes).",
            pytrace=False,
        )


@pytest.fixture(autouse=True)
def empty_workspace_registries():
    """Every registry empty at setup and at teardown, and no beat left running. Sync: it costs no loop anywhere."""
    clear_registries()
    yield
    try:
        fail_on_left_beats()
    finally:
        clear_registries()


@pytest_asyncio.fixture(autouse=True)
async def stop_workspace_beats(empty_workspace_registries):
    """Await the beats a test left, before the guard checks and the registries clear. Imported only by the conftests of
    the directories whose tests start beats (``services/agent_terminal``), so no other test gets a loop for it."""
    yield
    await stop_beats()
