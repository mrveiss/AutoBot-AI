# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM admin file browser roots come from SSOT, not an account home directory (#22149)."""

from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api import files, files_admin_paths, files_admin_raw
from autobot_shared.ssot_config import config

_SYSTEM_CONFIG_DIR = Path("/etc/autobot")
_SYSTEM_CONFIG_PATHS = (
    _SYSTEM_CONFIG_DIR,
    _SYSTEM_CONFIG_DIR / "slm-secrets.env",
    _SYSTEM_CONFIG_DIR / "service-keys" / "main-backend.env",
)


def test_no_root_contains_the_system_config_directory():
    for root in files_admin_paths._admin_roots():
        assert not _SYSTEM_CONFIG_DIR.is_relative_to(root)
        assert not Path(root).is_relative_to(_SYSTEM_CONFIG_DIR)


@pytest.mark.parametrize("path", _SYSTEM_CONFIG_PATHS)
@pytest.mark.parametrize("route", ["/files", "/files/read", "/files/raw"])
def test_system_config_paths_are_refused(route, path):
    app = FastAPI()
    app.include_router(files.router, prefix="/files")
    app.include_router(files_admin_raw.router, prefix="/files")
    app.dependency_overrides[files.check_admin_permission] = lambda: True
    app.dependency_overrides[files_admin_raw.check_admin_permission] = lambda: True
    response = TestClient(app, raise_server_exceptions=False).get(route, params={"path": str(path)})
    assert response.status_code == 400


def test_roots_are_the_install_base_then_the_logs_directory():
    roots = files_admin_paths._admin_roots()
    assert roots[0] == str(config.path.base_dir)
    assert len(roots) == 2


@pytest.mark.asyncio
async def test_roots_endpoint_serves_the_roots():
    assert await files.admin_browse_roots(True) == {"roots": files_admin_paths._admin_roots()}


def test_a_home_directory_is_not_browsable(tmp_path, monkeypatch):
    monkeypatch.setattr(files_admin_paths, "_admin_roots", lambda: [str(tmp_path / "base")])
    with pytest.raises(HTTPException):
        files_admin_paths._validate_admin_path(str(tmp_path / "home" / "x"))
