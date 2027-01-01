# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#24548: mark-synced records the commit it is told, and the node's status follows from it."""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _code_sync_import import import_code_sync  # noqa: E402
from _real_orm_import import build_real_modules, real_modules_swapped  # noqa: E402

code_sync = import_code_sync()
_REAL = build_real_modules(("models.database", "services.code_status"))
_LATEST, _OLDER = "a" * 40, "b" * 40
_SCHEMAS = Path(__file__).resolve().parents[2] / "models" / "schemas_code_sync.py"


def _marked(version, latest=_LATEST, stored=_LATEST, status="up_to_date"):
    """Call the handler for a node holding *stored*; return the node and the answer."""
    node = SimpleNamespace(code_version=stored, code_status=status)
    node_row = MagicMock()
    node_row.scalar_one_or_none.return_value = node
    setting_row = MagicMock()
    setting_row.scalar_one_or_none.return_value = SimpleNamespace(value=latest) if latest else None
    db = MagicMock(execute=AsyncMock(side_effect=[node_row, setting_row]), commit=AsyncMock())
    real = {"services.code_status": _REAL["services.code_status"]}
    with real_modules_swapped(_REAL), patch.dict(sys.modules, real), patch.object(code_sync, "select", MagicMock()):
        answer = asyncio.run(code_sync.mark_node_synced("n1", SimpleNamespace(version=version), db, {}))
    return node, answer


def test_after_a_normal_update_the_node_is_up_to_date() -> None:
    node, answer = _marked(_LATEST, stored=_OLDER, status="outdated")
    assert (node.code_version, node.code_status, answer.version) == (_LATEST, "up_to_date", _LATEST)


def test_after_a_rollback_the_node_is_at_the_chosen_commit_and_outdated() -> None:
    node, _ = _marked(_OLDER)
    assert (node.code_version, node.code_status) == (_OLDER, "outdated")


def test_without_a_version_no_commit_and_no_currency_is_claimed() -> None:
    node, answer = _marked(None, stored=_OLDER, status="up_to_date")
    assert (node.code_version, node.code_status, answer.version) == (_OLDER, "outdated", _OLDER)
    node, _ = _marked(None, stored=None, status="unknown")
    assert (node.code_version, node.code_status) == (None, "unknown")


def test_with_no_latest_version_the_stored_status_stays() -> None:
    node, _ = _marked(_OLDER, latest=None, status="unknown")
    assert (node.code_version, node.code_status) == (_OLDER, "unknown")


@pytest.mark.parametrize("version", ("", "abc123", "main", "A" * 40, "a" * 41))
def test_anything_but_a_full_commit_id_is_refused(version) -> None:
    namespace = {"__name__": "schemas_under_test"}
    exec(compile(_SCHEMAS.read_text(encoding="utf-8"), str(_SCHEMAS), "exec"), namespace)  # noqa: S102 - this repo
    with pytest.raises(ValueError):
        namespace["MarkSyncedRequest"](version=version)
    assert namespace["MarkSyncedRequest"]().version is None
    assert namespace["MarkSyncedRequest"](version=_LATEST).version == _LATEST
