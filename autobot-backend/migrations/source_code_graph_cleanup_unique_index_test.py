# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Revision 20261221_136 allows one pending code-graph cleanup proposal per source, and refuses to hide duplicates."""

import importlib.util
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa

_NAME = "20261221_136_approvals_pending_source_code_graph_cleanup_unique.py"
_INDEX = "uq_approvals_pending_source_code_graph_cleanup"


def _migration():
    spec = importlib.util.spec_from_file_location(
        "mig_source_graph_cleanup_unique_test", Path(__file__).parent / "versions" / _NAME
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_upgrade(mod, monkeypatch, source_ids):
    engine = sa.create_engine("sqlite://")  # canonical: ignore py-adhoc-db-engine
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE approvals (status TEXT, requested_by_agent TEXT, context JSON)"))
        for source_id in source_ids:
            conn.execute(
                sa.text(
                    "INSERT INTO approvals VALUES ('pending', 'source-code-graph-cleanup', "
                    "json_object('action', 'source_code_graph_cleanup', 'source_id', :s))"
                ),
                {"s": source_id},
            )

        def execute(statement):  # this SQLite predates ``->>``: the same path read with json_extract
            return conn.execute(
                sa.text(re.sub(r"context ->> '(\w+)'", r"json_extract(context, '$.\1')", str(statement)))
            )

        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"), execute=execute)
        create = MagicMock()
        monkeypatch.setattr(mod.op, "get_bind", lambda: bind)
        monkeypatch.setattr(mod.op, "create_index", create)
        monkeypatch.setattr(mod, "has_table", lambda _t: True)
        monkeypatch.setattr(mod, "has_index", lambda _t, _i: False)
        mod.upgrade()
    return create


def test_the_index_is_named_and_chained_after_the_current_head() -> None:
    mod = _migration()
    assert mod._INDEX == _INDEX
    assert (mod.revision, mod.down_revision) == ("20261221_136", "20261221_135")


def test_the_index_is_a_baseline_marker_of_its_revision() -> None:
    from migrations.baseline import INDEX_MARKERS

    assert INDEX_MARKERS["20261221_136"] == (("approvals", _INDEX),)


def test_the_upgrade_fails_naming_duplicates_and_creates_nothing(monkeypatch) -> None:
    mod = _migration()
    with pytest.raises(RuntimeError) as err:
        _run_upgrade(mod, monkeypatch, ["src-dup", "src-dup", "src-ok"])
    message = str(err.value)
    assert "src-dup (2 pending)" in message and "src-ok" not in message
    assert "Approvals inbox" in message and "Nothing was changed" in message


def test_the_upgrade_creates_the_index_when_every_source_has_one_proposal(monkeypatch) -> None:
    create = _run_upgrade(_migration(), monkeypatch, ["src-1", "src-2"])
    create.assert_called_once()
    assert create.call_args.args[0] == _INDEX
