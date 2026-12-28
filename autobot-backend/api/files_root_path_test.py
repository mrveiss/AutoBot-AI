#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The sandbox ROOT must be addressable as "/" (#11823).

`path="/"` survived the `if not path` early return, was stripped to "",
and validate_relative_path("") raises on empty segments — surfacing a
misleading 400 "Path outside sandbox not allowed" and making the root
unlistable for every endpoint built on the helper (list/create_directory/
upload/delete/...), i.e. the whole file browser.

Traversal protection must remain intact — asserted below.
"""

import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from testkit.api_module_loader import load_api_module

_BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _config_stub() -> types.ModuleType:
    """A real ``config`` module whose ``config_manager.get`` returns ``{}`` (#14217).

    ``utils.paths_manager.get_data_path()`` rejects any config value that is not a real str, and a MagicMock
    config makes the nested ``.get("data", {}).get("directory", "data")`` return mocks; an empty dict keeps it
    on its ordinary ``data/file_manager_root`` fallback.
    """
    stub = types.ModuleType("config")
    stub.config_manager = MagicMock()  # type: ignore[attr-defined]
    stub.config_manager.get.return_value = {}
    return stub


@pytest.fixture(scope="module")
def files_mod():
    return load_api_module("_files_root_test", _BACKEND_ROOT / "api/files.py", config_stub=_config_stub())


@pytest.mark.parametrize("root_path", ["/", "//", ""])
def test_root_paths_resolve_to_sandbox_root(files_mod, root_path):
    """ "/" is how the UI addresses the root — it must not 400."""
    assert files_mod.validate_and_resolve_path(root_path) == files_mod.sandbox_root()


@pytest.mark.parametrize(
    "evil",
    ["../etc/passwd", "foo/../../etc", "~/secrets", "%2e%2e/etc"],
)
def test_traversal_still_rejected(files_mod, evil):
    """Root-addressing fix must not weaken traversal protection."""
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        files_mod.validate_and_resolve_path(evil)
    assert exc.value.status_code == 400


def test_normal_relative_path_still_resolves_under_root(files_mod):
    resolved = files_mod.validate_and_resolve_path("subdir/file.txt")
    assert str(resolved).startswith(str(files_mod.sandbox_root()))
