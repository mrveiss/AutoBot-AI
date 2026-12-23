# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Speech providers are registered at startup, apart from the transcriber (#23678)."""

import ast
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from initialization import speech_startup

_REGISTRY_INIT = "voice_processing.providers.registry_init"


@pytest.mark.asyncio
async def test_registers_once_off_the_event_loop_with_the_transcriber_disabled(monkeypatch):
    monkeypatch.setenv("TRANSCRIBER_ENABLED", "false")
    threads = []
    stub = SimpleNamespace(initialize_providers=lambda: threads.append(threading.get_ident()))
    monkeypatch.setitem(sys.modules, _REGISTRY_INIT, stub)
    await speech_startup.register_speech_providers()
    assert len(threads) == 1 and threads[0] != threading.get_ident()


@pytest.mark.asyncio
async def test_a_failed_registration_is_logged_and_does_not_stop_startup(monkeypatch):
    def fail():
        raise RuntimeError("no vault")

    monkeypatch.setitem(sys.modules, _REGISTRY_INIT, SimpleNamespace(initialize_providers=fail))
    with patch.object(speech_startup.logger, "error") as error:
        await speech_startup.register_speech_providers()
    error.assert_called_once()


def test_startup_runs_it_once_as_its_own_step():
    tree = ast.parse(Path(__file__).with_name("lifespan.py").read_text(encoding="utf-8"))
    callers = [
        function.name
        for function in ast.walk(tree)
        if isinstance(function, ast.AsyncFunctionDef)
        for node in ast.walk(function)
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "register_speech_providers"
    ]
    assert callers == ["initialize_critical_services"]
