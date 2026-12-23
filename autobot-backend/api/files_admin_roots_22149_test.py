# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM admin file browser roots come from SSOT, not an account home directory (#22149)."""

import pytest
from fastapi import HTTPException

from api import files
from autobot_shared.ssot_config import config


def test_roots_are_the_install_base_then_logs_then_system_config():
    roots = files._admin_roots()
    assert roots[0] == str(config.path.base_dir)
    assert roots[2] == config.path.system_config_dir
    assert len(roots) == 3


@pytest.mark.asyncio
async def test_roots_endpoint_serves_the_roots():
    assert await files.admin_browse_roots(True) == {"roots": files._admin_roots()}


def test_a_home_directory_is_not_browsable(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "_admin_roots", lambda: [str(tmp_path / "base")])
    with pytest.raises(HTTPException):
        files._validate_admin_path(str(tmp_path / "home" / "x"))
