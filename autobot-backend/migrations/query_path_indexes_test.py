# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#22850: revision 20261208_130 creates the two query-path indexes, once, and the models declare the same ones."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_NAME = "20261208_130_query_path_indexes.py"
_EXPECTED = {
    "ix_secrets_owner_scope": ("secrets", ["owner_id", "scope"]),
    "ix_llc_work_products_work_item_created": ("llc_work_products", ["work_item_id", "created_at"]),
}


def _migration():
    spec = importlib.util.spec_from_file_location(
        "mig_query_path_indexes_test", Path(__file__).parent / "versions" / _NAME
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _upgrade(monkeypatch, present: set[str]) -> MagicMock:
    mod = _migration()
    create = MagicMock()
    monkeypatch.setattr(mod.op, "create_index", create)
    monkeypatch.setattr(mod, "has_table", lambda _t: True)
    monkeypatch.setattr(mod, "has_index", lambda _t, index: index in present)
    mod.upgrade()
    return create


def test_it_descends_from_mains_head():
    """Main's head when this landed was 20261205_129; a single head is required."""
    assert _migration().down_revision == "20261205_129"


def test_upgrade_creates_each_missing_index_on_its_query_columns(monkeypatch):
    created = {call.args[0]: (call.args[1], call.args[2]) for call in _upgrade(monkeypatch, set()).call_args_list}
    assert created == _EXPECTED


def test_a_rerun_creates_nothing(monkeypatch):
    assert not _upgrade(monkeypatch, set(_EXPECTED)).called


def test_a_missing_table_is_skipped(monkeypatch):
    mod = _migration()
    create = MagicMock()
    monkeypatch.setattr(mod.op, "create_index", create)
    monkeypatch.setattr(mod, "has_table", lambda _t: False)
    mod.upgrade()
    assert not create.called


@pytest.mark.parametrize(
    ("model_path", "attr"),
    [("models.secret", "Secret"), ("llc.models.work_product", "LLCWorkProduct")],
)
def test_the_model_declares_the_same_index(model_path, attr):
    """Model metadata and the migrated schema agree, so a create_all database gets the index too."""
    model = getattr(importlib.import_module(model_path), attr)
    declared = {index.name: [c.name for c in index.columns] for index in model.__table__.indexes}
    for name, (table, columns) in _EXPECTED.items():
        if table == model.__tablename__:
            assert declared.get(name) == columns, f"{attr} does not declare {name} on {columns}"


def test_baseline_marks_the_revision_index_only():
    """Adoption bracketing must RUN this revision, not stamp it: baseline lists both indexes."""
    from migrations.baseline import INDEX_MARKERS

    assert set(INDEX_MARKERS["20261208_130"]) == {(table, name) for name, (table, _c) in _EXPECTED.items()}
