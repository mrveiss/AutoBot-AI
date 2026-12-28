# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The backend's health answer says whether scanned pages can be read (#14511)."""

from __future__ import annotations

import ast
import asyncio
import sys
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


def test_a_program_that_fails_is_named_by_its_error_class_only(monkeypatch) -> None:
    def version() -> str:
        raise PermissionError(f"cannot start {_PROGRAM}")

    fake = types.SimpleNamespace(get_tesseract_version=version, pytesseract=types.SimpleNamespace())
    monkeypatch.setitem(sys.modules, "pytesseract", fake)
    monkeypatch.setitem(sys.modules, "pypdfium2", types.ModuleType("pypdfium2"))
    available, reason = ocr.ocr_availability()
    assert available is False
    assert "PermissionError" in reason and _PROGRAM not in reason


def test_the_running_application_registers_the_probe() -> None:
    """Registration is an import side effect, so the import in the system router is what makes it live."""
    tree = ast.parse((project_root() / "autobot-backend/api/system.py").read_text(encoding="utf-8"))
    imported = {alias.name for node in tree.body if isinstance(node, ast.Import) for alias in node.names}
    assert "api.ocr_health" in imported
    assert KnownProbes.OCR.value in list_registered_probes()
