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


@pytest.fixture(autouse=True)
def empty_workspace_registries():
    """Every registry empty at setup and at teardown (sync: a sync test gets no event loop from it)."""
    _clear(_SESSION_WORKSPACE, _SESSION_REGISTRIES)
    _clear(_WORKSPACE_FENCE, _FENCE_REGISTRIES)
    yield
    _clear(_SESSION_WORKSPACE, _SESSION_REGISTRIES)
    _clear(_WORKSPACE_FENCE, _FENCE_REGISTRIES)


@pytest_asyncio.fixture(autouse=True)
async def stop_workspace_beats(empty_workspace_registries):
    """Cancel and await the beats a test left (a beat is a task on that test's loop), before the registries clear."""
    yield
    beats = _beats()  # nothing to await unless the module is loaded and has beats
    for beat in beats:
        beat.cancel()
    try:
        await asyncio.gather(*beats, return_exceptions=True)
    except RuntimeError as e:  # a beat of another test's loop cannot be awaited on this one
        logger.warning("Could not await a workspace beat of another event loop: %s", e)
