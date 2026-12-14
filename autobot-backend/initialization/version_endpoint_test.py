# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23171: /api/version serves the release source's answer, with no literal in the route."""

import inspect

from fastapi import FastAPI
from fastapi.testclient import TestClient

from autobot_shared.release_info import ReleaseInfo
from initialization import endpoints


def _client(monkeypatch, info: ReleaseInfo) -> TestClient:
    monkeypatch.setattr(endpoints, "get_release_info", lambda: info)
    app = FastAPI()
    endpoints._register_version_route(app)
    return TestClient(app)


def test_tagged_release_is_served(monkeypatch):
    body = _client(monkeypatch, ReleaseInfo("0.11.0", "abc1234")).get("/api/version").json()
    assert (body["version"], body["released"], body["commit"]) == ("0.11.0", True, "abc1234")


def test_untagged_commit_is_unreleased_with_its_commit(monkeypatch):
    body = _client(monkeypatch, ReleaseInfo(None, "abc1234")).get("/api/version").json()
    assert (body["version"], body["released"], body["commit"]) == ("unreleased", False, "abc1234")


def test_no_version_literal_remains_in_the_route():
    source = inspect.getsource(endpoints._register_version_route)
    assert "0.0.1" not in source and '"dev"' not in source
