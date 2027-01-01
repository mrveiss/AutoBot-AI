# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Both file managers follow one rule: every test runs against ``/api/files`` and ``/api/sandbox/files`` (#24526).

The root is a ``tmp_path``; authentication is a stub of ``get_auth_middleware`` and the audit trail a list, so
no real path or credential is touched.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api import file_manager, files, sandbox_files
from api.file_manager_delete_guard import FOLDER_NOT_EMPTY, UNCOMMITTED_WORK, UNCOMMITTED_WORK_UNKNOWN
from autobot_shared.isolated_git import git, make_repo
from constants.error_constants import ERR_DIRECTORY_NOT_FOUND, ERR_FILE_NOT_FOUND, ERR_FILE_OR_DIR_NOT_FOUND
from dependencies import provide_security_layer
from tests._behaviour_app import assert_error_envelope, behaviour_client, build_app

_ROOT_REFUSED = {
    "detail": {"code": file_manager.ROOT_PROTECTED, "message": "The root folder cannot be deleted or renamed"}
}


@dataclass(frozen=True)
class _Address:
    """One of the two routers, and what is its own."""

    module: ModuleType
    url: str
    root_name: str
    content_url: str
    error_prefix: str
    operation: str


_ADDRESSES = [
    _Address(files, "/api/files", "sandbox_root", "/api/files/download", "FILES", ""),
    _Address(
        sandbox_files,
        "/api/sandbox/files",
        "sandbox_files_root",
        "/api/sandbox/files/view",
        "SANDBOX_FILES",
        "sandbox_",
    ),
]


@dataclass
class _Audit:
    """The audit trail: what ``SecurityLayer.audit_log`` was given."""

    records: list[tuple[str, str, str, dict[str, Any]]] = field(default_factory=list)

    def audit_log(self, action: str, user: str, outcome: str, details: dict[str, Any]) -> None:
        self.records.append((action, user, outcome, details))

    def only(self) -> tuple[str, str, str, dict[str, Any]]:
        assert len(self.records) == 1, self.records
        return self.records[0]


@dataclass
class _Manager:
    """A client of one address, its root, its audit trail and the permissions it asked for."""

    address: _Address
    client: TestClient
    root: Path
    audit: _Audit
    permission: SimpleNamespace

    def delete(self, path: str, **flags: bool):
        return self.client.delete(f"{self.address.url}/delete", params={"path": path, **flags})

    def rename(self, path: str, new_name: str):
        return self.client.post(f"{self.address.url}/rename", data={"path": path, "new_name": new_name})

    def create(self, path: str, name: str):
        return self.client.post(f"{self.address.url}/create_directory", data={"path": path, "name": name})

    def get(self, route: str, **params: str):
        return self.client.get(f"{self.address.url}/{route}", params=params)


@pytest.fixture(params=_ADDRESSES, ids=["files", "sandbox"])
def manager(request, tmp_path, monkeypatch) -> _Manager:
    """``a.txt`` (5 bytes), ``sub/b.txt`` (2 bytes) and the empty folder ``empty`` below the root."""
    address, root = request.param, (tmp_path / "root").resolve()
    (root / "sub").mkdir(parents=True)
    (root / "empty").mkdir()
    (root / "a.txt").write_text("hello", encoding="utf-8")
    (root / "sub" / "b.txt").write_text("hi", encoding="utf-8")
    permission, audit = SimpleNamespace(allowed=True, asked=[]), _Audit()

    async def _check(_request, asked):
        permission.asked.append(asked)
        return permission.allowed, {"username": "alice", "role": "user"}

    monkeypatch.setattr(files, "get_auth_middleware", lambda: SimpleNamespace(check_file_permissions=_check))
    ensure = files.ensure_sandbox_root if address.module is files else sandbox_files.ensure_sandbox_files_root
    monkeypatch.setattr(address.module, address.root_name, lambda: root)
    overrides = {ensure: lambda: None, provide_security_layer: lambda: audit}
    client = behaviour_client(build_app(address.module.router, address.url, overrides))
    return _Manager(address, client, root, audit, permission)


def _repo(path: Path) -> Path:
    make_repo(path)
    (path / "tracked.txt").write_text("committed\n", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "seed")
    return path


def _names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


# --------------------------------------------------------------------- delete


@pytest.mark.parametrize(
    ("path", "flags", "message"),
    [
        ("a.txt", {}, "File 'a.txt' deleted successfully"),
        ("empty", {}, "Directory 'empty' deleted successfully"),
        ("sub", {"recursive": True}, "Directory 'sub' and all contents deleted successfully"),
    ],
)
def test_delete_removes_what_was_named_and_nothing_else(manager, path, flags, message) -> None:
    response = manager.delete(path, **flags)

    assert (response.status_code, response.json()) == (200, {"message": message})
    assert _names(manager.root) == sorted({"a.txt", "empty", "sub"} - {path})
    action, user, outcome, details = manager.audit.only()
    assert (action, user, outcome, details["path"]) == ("file.delete", "alice", "success", path)
    assert details["user_role"] == "user"


@pytest.mark.parametrize("flags", [{}, {"force": True}])
def test_a_folder_with_content_needs_recursive(manager, flags) -> None:
    """No flag and ``force`` alone are both refused, in no git repository at all."""
    response = manager.delete("sub", **flags)

    detail = response.json()["detail"]
    assert (response.status_code, detail["code"], detail["count"]) == (409, FOLDER_NOT_EMPTY, 1)
    assert (manager.root / "sub" / "b.txt").exists()
    action, _user, outcome, details = manager.audit.only()
    assert (action, outcome, details["reason"]) == ("file.delete", "denied", FOLDER_NOT_EMPTY)


def test_a_clean_repository_needs_only_recursive(manager) -> None:
    repo = _repo(manager.root / "repo")

    assert manager.delete("repo", recursive=True).status_code == 200
    assert not repo.exists()
    assert manager.audit.only()[2] == "success"


def test_a_folder_with_uncommitted_work_needs_force(manager) -> None:
    repo = _repo(manager.root / "repo")
    (repo / "unsaved.txt").write_text("hours of work\n", encoding="utf-8")

    refused = manager.delete("repo", recursive=True)

    detail = refused.json()["detail"]
    assert (refused.status_code, detail["code"], detail["count"]) == (409, UNCOMMITTED_WORK, 1)
    assert (repo / "unsaved.txt").exists()
    assert manager.delete("repo", recursive=True, force=True).status_code == 200
    assert not repo.exists()
    assert [(record[2], record[3]["force"]) for record in manager.audit.records] == [
        ("denied", False),
        ("success", True),
    ]


@pytest.mark.parametrize("cause", ["fails", "times out"])
def test_a_folder_git_cannot_answer_for_needs_force(manager, monkeypatch, cause) -> None:
    repo = manager.root / "repo"
    if cause == "fails":
        (repo / ".git").mkdir(parents=True)
    else:
        _repo(repo)
        monkeypatch.setattr("api.file_manager_delete_guard._GIT_STATUS_TIMEOUT_SECONDS", 0)

    refused = manager.delete("repo", recursive=True)

    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, UNCOMMITTED_WORK_UNKNOWN)
    assert repo.exists()
    assert manager.delete("repo", recursive=True, force=True).status_code == 200
    assert not repo.exists()


@pytest.mark.parametrize("path", ["", "/", ".", "link-to-root"])
def test_the_root_cannot_be_deleted(manager, path) -> None:
    (manager.root / "link-to-root").symlink_to(manager.root)

    response = manager.delete(path, recursive=True, force=True)

    assert (response.status_code, response.json()) == (400, _ROOT_REFUSED)
    assert _names(manager.root) == ["a.txt", "empty", "link-to-root", "sub"]
    _action, _user, outcome, details = manager.audit.only()
    assert (outcome, details["reason"]) == ("denied", file_manager.ROOT_PROTECTED)


def test_delete_refuses_a_link_that_leaves_the_root(manager, tmp_path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "kept.txt").write_text("x", encoding="utf-8")
    (manager.root / "link").symlink_to(outside)

    response = manager.delete("link", recursive=True, force=True)

    assert (response.status_code, response.json()) == (400, {"detail": "Path outside sandbox not allowed"})
    assert (outside / "kept.txt").exists()
    assert manager.audit.only()[2] == "denied"


def test_delete_of_a_missing_path_is_a_404_recorded_as_failed(manager) -> None:
    response = manager.delete("nope.txt")

    assert (response.status_code, response.json()) == (404, {"detail": ERR_FILE_OR_DIR_NOT_FOUND})
    assert manager.audit.only()[2] == "failed"


def test_a_delete_that_fails_is_recorded_once_as_failed(manager, monkeypatch) -> None:
    def _fail(_folder):
        raise OSError("disk")

    monkeypatch.setattr(file_manager, "shutil", SimpleNamespace(rmtree=_fail))

    response = manager.delete("sub", recursive=True)

    operation = f"{manager.address.operation}delete_file"
    assert_error_envelope(response, 500, "server_error", operation, prefix=manager.address.error_prefix)
    _action, _user, outcome, details = manager.audit.only()
    assert (outcome, details["reason"]) == ("failed", "OSError")


def test_a_folder_filled_after_it_was_counted_as_empty_stays(manager, monkeypatch) -> None:
    checked = file_manager.require_deletable

    async def _then_filled(root, folder, *args, **flags):
        await checked(root, folder, *args, **flags)
        await asyncio.to_thread((folder / "late.txt").write_text, "x", encoding="utf-8")

    monkeypatch.setattr(file_manager, "require_deletable", _then_filled)

    response = manager.delete("empty", recursive=True)

    assert response.status_code == 500
    assert _names(manager.root / "empty") == ["late.txt"]


# --------------------------------------------------------------------- rename


def test_rename_moves_the_item_and_records_it(manager) -> None:
    response = manager.rename("sub/b.txt", "c.txt")

    body = response.json()
    assert (response.status_code, body["message"]) == (200, "Successfully renamed to 'c.txt'")
    assert (body["item_info"]["name"], body["item_info"]["path"]) == ("c.txt", "sub/c.txt")
    assert _names(manager.root / "sub") == ["c.txt"]
    action, user, outcome, details = manager.audit.only()
    assert (action, user, outcome) == ("file_rename", "alice", "success")
    assert (details["old_path"], details["new_path"], details["type"]) == ("sub/b.txt", "sub/c.txt", "file")


@pytest.mark.parametrize("new_name", ["../x", "sub/x", "sub\\x", "..", ".", "a\x00b"])
def test_a_new_name_is_one_path_part(manager, new_name) -> None:
    response = manager.rename("a.txt", new_name)

    assert (response.status_code, response.json()) == (400, {"detail": "Invalid file/directory name"})
    assert _names(manager.root) == ["a.txt", "empty", "sub"]
    assert manager.audit.only()[2] == "denied"


@pytest.mark.parametrize(
    ("path", "new_name", "status", "detail", "outcome"),
    [
        ("a.txt", "sub", 409, "A file or directory named 'sub' already exists", "denied"),
        ("a.txt", "dangling", 409, "A file or directory named 'dangling' already exists", "denied"),
        ("nope.txt", "c.txt", 404, ERR_FILE_OR_DIR_NOT_FOUND, "failed"),
    ],
)
def test_rename_refuses_a_taken_name_or_a_missing_item(manager, path, new_name, status, detail, outcome) -> None:
    (manager.root / "dangling").symlink_to(manager.root / "gone")

    response = manager.rename(path, new_name)

    assert (response.status_code, response.json()) == (status, {"detail": detail})
    assert _names(manager.root) == ["a.txt", "dangling", "empty", "sub"]
    assert manager.audit.only()[2] == outcome


@pytest.mark.parametrize("path", ["/", "."])
def test_the_root_cannot_be_renamed(manager, path) -> None:
    response = manager.rename(path, "other")

    assert (response.status_code, response.json()) == (400, _ROOT_REFUSED)
    assert manager.root.is_dir()
    assert manager.audit.only()[2] == "denied"


# --------------------------------------------------------------------- create folder


def test_create_folder_makes_it_and_records_it(manager) -> None:
    response = manager.create("sub", "deeper")

    body = response.json()
    assert (response.status_code, body["message"]) == (200, "Directory 'deeper' created successfully")
    assert (body["directory_info"]["name"], body["directory_info"]["path"]) == ("deeper", "sub/deeper")
    assert (manager.root / "sub" / "deeper").is_dir()
    action, user, outcome, details = manager.audit.only()
    assert (action, user, outcome, details["path"]) == ("directory_create", "alice", "success", "sub/deeper")


@pytest.mark.parametrize(
    ("name", "status", "detail"),
    [
        ("b.txt", 409, "Directory already exists"),
        ("../x", 400, "Invalid directory name"),
        (".", 400, "Invalid directory name"),
    ],
)
def test_create_folder_refuses_a_taken_or_unsafe_name(manager, name, status, detail) -> None:
    response = manager.create("sub", name)

    assert (response.status_code, response.json()) == (status, {"detail": detail})
    assert _names(manager.root / "sub") == ["b.txt"]
    assert manager.audit.only()[2] == "denied"


# --------------------------------------------------------------------- permission


@pytest.mark.parametrize(
    ("call", "asked"),
    [
        (lambda m: m.delete("sub", recursive=True, force=True), "delete"),
        (lambda m: m.rename("a.txt", "z.txt"), "upload"),
        (lambda m: m.create("sub", "deeper"), "upload"),
    ],
    ids=["delete", "rename", "create"],
)
def test_a_caller_without_the_permission_changes_nothing(manager, call, asked) -> None:
    manager.permission.allowed = False

    response = call(manager)

    assert response.status_code == 403
    assert manager.permission.asked == [asked]
    assert (_names(manager.root), _names(manager.root / "sub")) == (["a.txt", "empty", "sub"], ["b.txt"])


# --------------------------------------------------------------------- view, preview, tree, stats


def test_view_returns_the_text_content_and_info(manager) -> None:
    body = manager.get("view/a.txt").json()

    assert (body["content"], body["is_text"]) == ("hello", True)
    assert (body["file_info"]["name"], body["file_info"]["path"], body["file_info"]["size"]) == ("a.txt", "a.txt", 5)


def test_view_of_a_binary_file_returns_info_without_content(manager) -> None:
    (manager.root / "p.png").write_bytes(b"\x89PNG\x00")

    body = manager.get("view/p.png").json()

    assert (body["content"], body["is_text"]) == (None, False)
    assert body["file_info"]["mime_type"] == "image/png"


def test_preview_of_text_carries_the_content_and_the_address_of_the_file(manager) -> None:
    assert manager.get("preview", path="a.txt").json() == {
        "type": "text",
        "url": f"{manager.address.content_url}/a.txt",
        "content": "hello",
        "mime_type": "text/plain",
        "size": 5,
        "name": "a.txt",
    }


@pytest.mark.parametrize(
    ("name", "data", "kind"),
    [("p.png", b"\x89PNG", "image"), ("d.pdf", b"%PDF", "pdf"), ("x.txt", b"\xff\xfe", "binary")],
)
def test_preview_classifies_the_file_kind_without_content_for_non_text(manager, name, data, kind) -> None:
    (manager.root / name).write_bytes(data)

    body = manager.get("preview", path=name).json()

    assert (body["type"], body["content"]) == (kind, None)


def test_tree_nests_directories_before_files_with_relative_paths(manager) -> None:
    body = manager.get("tree").json()

    assert body["path"] == ""
    empty, sub, a_txt = body["tree"]
    assert (empty["name"], empty["children"]) == ("empty", [])
    assert (sub["name"], sub["type"], sub["path"]) == ("sub", "directory", "sub")
    assert [(c["name"], c["path"], c["size"]) for c in sub["children"]] == [("b.txt", "sub/b.txt", 2)]
    assert (a_txt["name"], a_txt["type"], a_txt["size"], a_txt["extension"]) == ("a.txt", "file", 5, ".txt")


@pytest.mark.parametrize(
    ("route", "path", "status", "detail"),
    [
        ("tree", "nope", 404, ERR_DIRECTORY_NOT_FOUND),
        ("tree", "a.txt", 400, "Path is not a directory"),
        ("preview", "nope.txt", 404, ERR_FILE_NOT_FOUND),
        ("preview", "sub", 400, "Path is not a file"),
    ],
)
def test_a_read_refuses_a_missing_path_or_the_wrong_kind(manager, route, path, status, detail) -> None:
    response = manager.get(route, path=path)

    assert (response.status_code, response.json()) == (status, {"detail": detail})


def test_stats_counts_the_root_and_reports_its_limits(manager) -> None:
    body = manager.get("stats").json()

    assert (body["total_files"], body["total_directories"], body["total_size"]) == (2, 2, 7)
    assert body["sandbox_root"] == str(manager.root)
    assert body["max_file_size_mb"] == files.MAX_FILE_SIZE // (1024 * 1024)
    assert ".txt" in body["allowed_extensions"]
    assert body["allowed_extensions"] == sorted(body["allowed_extensions"])
