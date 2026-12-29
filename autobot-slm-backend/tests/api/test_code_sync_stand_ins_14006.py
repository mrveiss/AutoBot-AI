# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The stand-ins for the response models keep what an endpoint returns (#14006)."""

from __future__ import annotations

import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _code_sync_import as helper  # noqa: E402

_SOURCE = """
class Base(BaseModel):
    shared: str

class Report(Base):
    source_dir: str
    drifted: list = []
    limit: int = Field(default=3, ge=1)
    label: str = Field(..., min_length=1)
    stamp: datetime = Field(default_factory=now)
    {extra}
"""


def _report_class(tmp_path: Path, extra: str) -> type:
    (tmp_path / "schemas.py").write_text(_SOURCE.format(extra=extra), encoding="utf-8")
    return helper._stand_in("Report", helper._model_classes(tmp_path))


def test_values_survive_and_defaults_are_those_of_the_source(tmp_path) -> None:
    anything = MagicMock()
    report = _report_class(tmp_path, "reason: str | None = None")(source_dir="/s", shared="b", reason=anything)
    assert (report.source_dir, report.shared, report.reason) == ("/s", "b", anything)
    assert (report.drifted, report.limit, report.label, report.stamp) == ([], 3, None, None)


def test_a_field_removed_from_the_source_is_gone_from_the_stand_in(tmp_path) -> None:
    """The regression that a test of a response is for."""
    report = _report_class(tmp_path, "pass")(source_dir="/s", reason="dropped by the model")
    with pytest.raises(AttributeError):
        report.reason


@pytest.mark.parametrize("name", helper._schema_class_names())
def test_every_model_that_code_sync_imports_has_its_fields(name) -> None:
    assert helper._stand_in(name, helper._model_classes()).model_fields, f"{name} was not found under models/"


def test_a_test_gets_the_stand_ins_whatever_the_module_was_imported_with(monkeypatch) -> None:
    """Other test files import it with ``dict`` for every model, and it stays cached that way."""
    module = types.ModuleType("api.code_sync")
    for name in helper._schema_class_names():
        setattr(module, name, dict)
    helper.bind_stand_ins(monkeypatch, module)
    assert module.FileDriftReport(source_dir="/s").source_dir == "/s"
