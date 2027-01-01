# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The admin file browser and the merge-conflict routes stay out of source checkouts (#12358)."""

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import api.files as files_api
from api import files_admin_paths, merge_conflict_resolution
from autobot_shared.security.path_http import PATH_REFUSED_DETAIL, require_project_path
from tests._checkout_tree import build_checkout_tree

CONFLICT = "<<<<<<< HEAD\nx = 1\n=======\nx = 2\n>>>>>>> branch\n"
RESOLVED = "x = 3\n"


@pytest.fixture
def tree(tmp_path, monkeypatch):
    built = build_checkout_tree(tmp_path, monkeypatch)
    monkeypatch.setattr(files_admin_paths, "_admin_roots", lambda: [str(built.project)])
    monkeypatch.setattr(merge_conflict_resolution, "PROJECT_ALLOWED_ROOTS", (str(built.project),))
    return built


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(merge_conflict_resolution.router)
    app.dependency_overrides[merge_conflict_resolution.check_admin_permission] = lambda: True
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def files_client():
    app = FastAPI()
    app.include_router(files_api.router, prefix="/files")
    app.dependency_overrides[files_api.ensure_sandbox_root] = lambda: None
    app.dependency_overrides[files_api.check_admin_permission] = lambda: True
    return TestClient(app, raise_server_exceptions=False)


def _apply(client, path):
    body = {"file_path": str(path), "resolved_content": RESOLVED, "create_backup": False}
    return client.post("/apply", json=body)


def test_project_path_accepts_a_project_file_as_sent(tree):
    assert require_project_path(str(tree.allowed), must_exist=True) == str(tree.allowed)


def test_project_path_refuses_alike_whether_or_not_the_file_exists(tree):
    missing = tree.checkout / "missing.py"
    for path in [*tree.refused, str(missing), str(tree.project / "missing.py")]:
        with pytest.raises(HTTPException) as refusal:
            require_project_path(path, must_exist=True)
        assert (refusal.value.status_code, refusal.value.detail) == (400, PATH_REFUSED_DETAIL)


def test_admin_browser_opens_a_project_file(tree):
    assert files_admin_paths._validate_admin_path(str(tree.allowed)) == tree.allowed


def test_admin_browser_refuses_a_checkout_and_anything_outside(tree):
    for path in [*tree.refused, str(tree.checkout.parent)]:
        with pytest.raises(HTTPException) as refusal:
            files_admin_paths._validate_admin_path(path)
        assert refusal.value.detail == PATH_REFUSED_DETAIL


def test_admin_listing_leaves_checkouts_out(tree):
    data = [item["name"] for item in files_admin_paths._visible_items(tree.project / "data")]
    source = [item["name"] for item in files_admin_paths._visible_items(tree.project / "src")]

    assert "code-sources" not in data
    assert "to_checkout" not in source
    assert "allowed.py" in source


@pytest.mark.parametrize("route", ["/analyze", "/resolve", "/apply"])
def test_merge_routes_refuse_a_checkout_and_anything_outside(tree, client, route):
    for path in tree.refused:
        body = {"file_path": path, "resolved_content": RESOLVED, "create_backup": False}
        response = client.post(route, json=body)
        assert response.json()["detail"] == PATH_REFUSED_DETAIL
    assert RESOLVED != tree.private.read_text(encoding="utf-8")


def test_apply_writes_a_file_that_has_conflict_markers(tree, client):
    target = tree.project / "src" / "conflicted.py"
    target.write_text(CONFLICT, encoding="utf-8")

    assert _apply(client, target).status_code == 200
    assert target.read_text(encoding="utf-8") == RESOLVED


def test_apply_leaves_a_source_file_without_markers_unchanged(tree, client):
    before = tree.allowed.read_text(encoding="utf-8")

    response = _apply(client, tree.allowed)

    assert response.status_code == 400
    assert tree.allowed.read_text(encoding="utf-8") == before


def test_apply_writes_any_file_type_that_has_conflict_markers(tree, client):
    target = tree.project / "src" / "conflicted.vue"
    target.write_text(CONFLICT, encoding="utf-8")

    assert _apply(client, target).status_code == 200
    assert target.read_text(encoding="utf-8") == RESOLVED


def test_apply_leaves_a_vue_file_without_markers_unchanged(tree, client):
    target = tree.project / "src" / "clean.vue"
    target.write_text("<template />\n", encoding="utf-8")

    assert _apply(client, target).status_code == 400
    assert target.read_text(encoding="utf-8") == "<template />\n"


def test_merge_check_answers_for_a_project_file_only(tree, client):
    assert client.get("/check", params={"file_path": str(tree.allowed)}).status_code == 200
    for path in tree.refused:
        assert client.get("/check", params={"file_path": path}).json()["detail"] == PATH_REFUSED_DETAIL


def test_admin_read_route_reads_a_project_file_only(tree, files_client):
    assert files_client.get("/files/read", params={"path": str(tree.allowed)}).status_code == 200
    for path in tree.refused:
        response = files_client.get("/files/read", params={"path": path})
        assert (response.status_code, response.json()["detail"]) == (400, PATH_REFUSED_DETAIL)


def test_admin_list_route_names_no_checkout(tree, files_client):
    listing = files_client.get("/files", params={"path": str(tree.project / "data")})

    assert listing.status_code == 200
    assert listing.json()["files"] == []
    assert files_client.get("/files", params={"path": str(tree.checkout)}).status_code == 400


def test_apply_leaves_a_secret_file_unchanged_and_copies_nothing(tree, client):
    secret = tree.project / "src" / ".env"
    secret.write_text(CONFLICT, encoding="utf-8")
    before = sorted(tree.project.joinpath("src").iterdir())
    body = {"file_path": str(secret), "resolved_content": RESOLVED, "create_backup": True}

    response = client.post("/apply", json=body)

    assert (response.status_code, response.json()["detail"]) == (400, PATH_REFUSED_DETAIL)
    assert secret.read_text(encoding="utf-8") == CONFLICT
    assert sorted(tree.project.joinpath("src").iterdir()) == before


def test_resolve_returns_nothing_of_a_secret_file(tree, client):
    secret = tree.project / "src" / ".env"
    secret.write_text(CONFLICT, encoding="utf-8")

    response = client.post("/resolve", json={"file_path": str(secret)})

    assert (response.status_code, response.json()["detail"]) == (400, PATH_REFUSED_DETAIL)
    assert "x = 1" not in response.text and "x = 2" not in response.text


@pytest.mark.parametrize("route", ["/resolve", "/apply"])
def test_merge_routes_refuse_a_file_in_a_secret_directory(tree, client, route):
    secret = tree.project / ".kube" / "config"
    secret.parent.mkdir()
    secret.write_text(CONFLICT, encoding="utf-8")
    body = {"file_path": str(secret), "resolved_content": RESOLVED, "create_backup": False}

    response = client.post(route, json=body)

    assert (response.status_code, response.json()["detail"]) == (400, PATH_REFUSED_DETAIL)
    assert secret.read_text(encoding="utf-8") == CONFLICT


def test_analyze_judges_the_file_a_link_leads_to(tree, client):
    (tree.project / "src" / ".env").write_text(CONFLICT, encoding="utf-8")
    link = tree.project / "src" / "x.py"
    link.symlink_to(tree.project / "src" / ".env")

    response = client.post("/analyze", json={"file_path": str(link)})

    assert (response.status_code, response.json()["detail"]) == (400, PATH_REFUSED_DETAIL)


def _conflicted(tree, name):
    file = tree.project / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(CONFLICT, encoding="utf-8")
    return file


@pytest.mark.parametrize("name", ["src/envelope_secrets.py", "src/views/secrets/panel.py"])
def test_analyze_takes_a_source_file_named_after_its_subject(tree, client, name):
    response = client.post("/analyze", json={"file_path": str(_conflicted(tree, name))})

    assert response.status_code == 200


@pytest.mark.parametrize("route", ["/analyze", "/resolve", "/apply"])
@pytest.mark.parametrize(
    "name", [".env", ".kube/config", "id_rsa", "secrets.key", "credentials.json", "secrets/prod.json"]
)
def test_merge_routes_refuse_a_file_that_holds_secrets(tree, client, route, name):
    secret = _conflicted(tree, name)
    body = {"file_path": str(secret), "resolved_content": RESOLVED, "create_backup": False}

    response = client.post(route, json=body)

    assert (response.status_code, response.json()["detail"]) == (400, PATH_REFUSED_DETAIL)
    assert secret.read_text(encoding="utf-8") == CONFLICT
