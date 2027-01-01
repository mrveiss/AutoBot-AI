# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#21873: ``/code-source/notify`` takes a full commit id and known role names only."""

import asyncio
import contextlib
import importlib
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _real_orm_import import build_real_modules, load_real_module, real_modules_swapped  # noqa: E402

_REAL = build_real_modules(("models.database",))
_NOTIFY_FILE = Path(__file__).resolve().parents[2] / "api" / "_code_source_notify.py"


@contextlib.contextmanager
def _notify_module():
    before = sys.modules.get("_notify_under_test")
    with real_modules_swapped(_REAL):
        importlib.import_module("fastapi")
        yield load_real_module("_notify_under_test", _NOTIFY_FILE)
    if before is None:
        sys.modules.pop("_notify_under_test", None)


@pytest.mark.parametrize("commit", ("a" * 40, "0" * 64))
def test_a_full_commit_id_is_accepted(commit) -> None:
    with _notify_module() as notify:
        assert notify.CodeNotification(node_id="n", commit=commit).commit == commit


@pytest.mark.parametrize("commit", ("", "abc123", "a" * 12, "A" * 40, "g" * 40, "a" * 41, "main", "a" * 40 + "\n"))
def test_anything_else_is_refused(commit) -> None:
    with _notify_module() as notify, pytest.raises(ValueError):
        notify.CodeNotification(node_id="n", commit=commit)


def test_an_unknown_role_is_refused_and_a_known_one_is_not() -> None:
    found = MagicMock()
    found.scalars.return_value.all.return_value = ["backend"]
    db = MagicMock(execute=AsyncMock(return_value=found))
    with _notify_module() as notify:
        asyncio.run(notify.reject_unknown_roles(db, ["backend"]))
        with pytest.raises(Exception) as refused:
            asyncio.run(notify.reject_unknown_roles(db, ["backend", "nothing"]))
    assert refused.value.status_code == 422
