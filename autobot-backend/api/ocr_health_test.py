# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The backend's health answer says whether scanned pages can be read (#14511)."""

from __future__ import annotations

import ast
import asyncio
import builtins
import sys
import threading
import types

import pytest

import api.ocr_health as probe_module
from api.system_health import KnownProbes, list_registered_probes
from autobot_shared.paths import project_root
from media.document import ocr

_PROGRAM = "/somewhere/private/tesseract"


def _report(available: bool, reason: str = "") -> dict:
    return {"available": available, "reason": reason, "dpi": 200, "max_pages": 50, "tesseract_cmd": _PROGRAM}


@pytest.mark.parametrize(
    ("enabled", "available", "expected"),
    [(True, True, "ok"), (True, False, "degraded"), (False, False, "not_applicable")],
)
def test_each_state_has_its_probe_status(monkeypatch, enabled, available, expected) -> None:
    monkeypatch.setattr(probe_module, "ocr_enabled", lambda: enabled)
    monkeypatch.setattr(probe_module, "ocr_environment_report", lambda: _report(available, "pytesseract is missing"))
    health = asyncio.run(probe_module.probe_ocr())
    assert health.status == expected
    assert ("pytesseract is missing" in (health.detail or "")) is (expected == "degraded")
    assert _PROGRAM not in health.model_dump_json()


def test_requests_during_a_look_that_hangs_start_no_second_one(monkeypatch) -> None:
    begun, go_on = [], threading.Event()

    def slow_report() -> dict:
        begun.append(True)
        go_on.wait(30)
        return _report(True)

    async def ask() -> str:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(probe_module.probe_ocr(), timeout=0.1)  # as the health answer does
        second = asyncio.ensure_future(probe_module.probe_ocr())
        await asyncio.wait({second}, timeout=0.1)
        go_on.set()
        return (await second).status

    monkeypatch.setattr(probe_module, "ocr_enabled", lambda: True)
    monkeypatch.setattr(probe_module, "ocr_environment_report", slow_report)
    assert asyncio.run(ask()) == "ok"
    assert len(begun) == 1


@pytest.mark.parametrize("error", [PermissionError, SystemExit])
def test_a_program_that_fails_is_named_by_its_error_class_only(monkeypatch, error) -> None:
    def version() -> str:
        raise error(f"cannot start {_PROGRAM}")

    fake = types.SimpleNamespace(get_tesseract_version=version, pytesseract=types.SimpleNamespace())
    monkeypatch.setitem(sys.modules, "pytesseract", fake)
    monkeypatch.setitem(sys.modules, "pypdfium2", types.ModuleType("pypdfium2"))
    available, reason = ocr.ocr_availability()
    assert available is False
    assert error.__name__ in reason and _PROGRAM not in reason


@pytest.mark.parametrize(("languages", "expected"), [(["eng", "osd"], True), (["osd"], False)])
def test_a_program_without_its_language_data_cannot_read(monkeypatch, languages, expected) -> None:
    fake = types.SimpleNamespace(
        get_tesseract_version=lambda: "5.0", get_languages=lambda: languages, pytesseract=types.SimpleNamespace()
    )
    monkeypatch.setitem(sys.modules, "pytesseract", fake)
    monkeypatch.setitem(sys.modules, "pypdfium2", types.ModuleType("pypdfium2"))
    available, reason = ocr.ocr_availability()
    assert available is expected
    assert ("language data" in reason) is not expected


@pytest.mark.parametrize("package", ["pytesseract", "pypdfium2"])
@pytest.mark.parametrize("error", [ImportError, OSError, RuntimeError])
def test_a_package_that_cannot_be_loaded_degrades_and_is_named(monkeypatch, package, error) -> None:
    """Raised out of the look, any of them would turn the whole system's status to "down"."""
    real_import = builtins.__import__

    def broken(name, *args, **kwargs):
        if name == package:
            raise error("broken installation")
        return real_import(name, *args, **kwargs)

    monkeypatch.setitem(sys.modules, "pytesseract", types.SimpleNamespace(pytesseract=types.SimpleNamespace()))
    monkeypatch.setattr(builtins, "__import__", broken)
    available, reason = ocr.ocr_availability()
    assert available is False and package in reason


def test_the_running_application_registers_the_probe() -> None:
    """Registration is an import side effect, so the import in the system router is what makes it live."""
    tree = ast.parse((project_root() / "autobot-backend/api/system.py").read_text(encoding="utf-8"))
    imported = {alias.name for node in tree.body if isinstance(node, ast.Import) for alias in node.names}
    assert "api.ocr_health" in imported
    assert KnownProbes.OCR.value in list_registered_probes()
