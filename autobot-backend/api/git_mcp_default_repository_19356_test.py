# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A git request that names no repository gets the one the allow-list holds (#19356)."""

import pytest

from api import git_mcp
from api import schemas_code as schemas

_REQUESTS = [
    schemas.GitStatusRequest,
    schemas.GitLogRequest,
    schemas.GitDiffRequest,
    schemas.GitBranchRequest,
    schemas.GitBlameRequest,
    schemas.GitShowRequest,
]


@pytest.mark.parametrize("model", _REQUESTS, ids=lambda model: model.__name__)
def test_the_default_repository_stays_allowed_when_the_root_changes_later(model, monkeypatch, tmp_path) -> None:
    """The allow-list is built once, at import; a default resolved per request could leave it."""
    monkeypatch.setenv("AUTOBOT_PROJECT_ROOT", str(tmp_path))
    default = model.model_fields["repo_path"].get_default(call_default_factory=True)
    assert default in git_mcp.ALLOWED_REPOSITORIES
