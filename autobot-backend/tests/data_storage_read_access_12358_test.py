# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The data-storage reads need an administrator, and name no source checkout (#12358)."""

from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.data_storage as data_storage
from autobot_shared.security import path_validator

READS = [
    "/data-storage/stats",
    "/data-storage/databases",
    "/data-storage/category/reports",
    "/data-storage/conversations/summary",
]


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "code-sources" / "source-a").mkdir(parents=True)
    (data / "reports").mkdir()
    (data / "reports" / "one.txt").write_text("x", encoding="utf-8")
    (data / "reports" / "linked").symlink_to(data / "code-sources" / "source-a")
    monkeypatch.setattr(path_validator, "project_root", lambda: tmp_path)
    monkeypatch.setattr(data_storage, "DATA_DIR", data)
    monkeypatch.setattr(data_storage, "legacy_conversation_transcripts_dir", lambda: data / "transcripts")
    return data


@pytest.fixture
def client(real_auth_middleware):
    """The routes' own gate is replaced by the REAL ``check_admin_permission``."""
    app = FastAPI()
    app.include_router(data_storage.router)
    app.dependency_overrides[data_storage.check_admin_permission] = real_auth_middleware.check_admin_permission
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def as_user(real_auth_middleware):
    def _patch(user):
        return patch.object(real_auth_middleware, "resolve_human_user", AsyncMock(return_value=user))

    return _patch


@pytest.fixture
def admin(client, as_user):
    with as_user({"username": "root", "role": "admin"}):
        yield client


@pytest.mark.parametrize("route", READS)
def test_anonymous_read_is_refused(client, as_user, data_dir, route):
    with as_user(None):
        assert client.get(route).status_code == 401


@pytest.mark.parametrize("route", READS)
def test_non_admin_read_is_refused(client, as_user, data_dir, route):
    with as_user({"username": "bob", "role": "user"}), patch("auth_rbac.audit_role_denied"):
        assert client.get(route).status_code == 403


def test_category_lists_its_own_files_and_no_link_into_a_checkout(admin, data_dir):
    response = admin.get("/data-storage/category/reports")

    assert response.status_code == 200
    assert [entry["name"] for entry in response.json()["files"]] == ["one.txt"]


def test_the_checkout_folder_answers_like_a_missing_one(admin, data_dir):
    assert admin.get("/data-storage/category/code-sources").status_code == 404
    assert admin.get("/data-storage/category/no-such-folder").status_code == 404


def test_listing_the_data_folder_itself_leaves_the_checkout_folder_out(admin, data_dir):
    response = admin.get("/data-storage/category/%2E")

    assert response.status_code == 200
    assert [entry["name"] for entry in response.json()["files"]] == ["reports"]


@pytest.mark.parametrize("route", [route for route in READS if "/category/" not in route])
def test_admin_read_is_answered(admin, data_dir, route):
    assert admin.get(route).status_code == 200


def test_a_link_to_nothing_does_not_break_the_listing(admin, data_dir):
    (data_dir / "reports" / "dangling").symlink_to(data_dir / "reports" / "gone")

    response = admin.get("/data-storage/category/reports")

    assert response.status_code == 200
    assert [entry["name"] for entry in response.json()["files"]] == ["one.txt"]
