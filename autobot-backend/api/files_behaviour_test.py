# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""TestClient behaviour tests for the ``api.files`` sandbox endpoints (#22754).

Replaces the ``inspect.getsource`` string assertions that ``TestBatch26`` to ``TestBatch30``
(list, upload, download, view, rename, preview, delete, create-directory, tree, stats) made about
``api.files``. The contract judged here is what a caller sees: the success shape, the status of each
refusal (permission 403, missing 404, wrong kind 400, existing 409, traversal 400), the side effect on
the sandbox, and the ``@with_error_handling`` envelope (``FILES`` prefix) when a dependency raises,
which never echoes the internal exception.

The sandbox is a ``tmp_path`` the module's ``sandbox_root`` is patched to; authentication is a stub of
``get_auth_middleware`` and the audit sink is a mock, so no real path or credential is touched.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from api import files as files_api
from constants.error_constants import (
    ERR_DIRECTORY_NOT_FOUND,
    ERR_FILE_NOT_FOUND,
    ERR_FILE_OR_DIR_NOT_FOUND,
)
from tests._behaviour_app import LEAK, assert_error_envelope, behaviour_client, build_app

_USER = {"username": "alice", "role": "user"}
_TRAVERSAL = "Invalid path: path traversal not allowed"
_NOT_A_DIR, _NOT_A_FILE = "Path is not a directory", "Path is not a file"


async def _no_emit(_target) -> None:
    return None


@pytest.fixture
def root(tmp_path, monkeypatch):
    """The sandbox: a real ``tmp_path`` the endpoints resolve every path under."""
    monkeypatch.setattr(files_api, "sandbox_root", lambda: tmp_path.resolve())
    monkeypatch.setattr(files_api, "_emit_document_uploaded", _no_emit)
    return tmp_path.resolve()


@pytest.fixture
def auth(root, monkeypatch) -> SimpleNamespace:
    """The permission stub: records each permission asked; ``allowed`` and ``error`` steer the answer."""
    state = SimpleNamespace(allowed=True, error=None, asked=[])

    async def _check(_request, permission):
        state.asked.append(permission)
        if state.error:
            raise state.error
        return state.allowed, dict(_USER)

    monkeypatch.setattr(files_api, "get_auth_middleware", lambda: SimpleNamespace(check_file_permissions=_check))
    return state


@pytest.fixture
def audit() -> MagicMock:
    return MagicMock()


@pytest.fixture
def client(auth, audit):
    overrides = {files_api.ensure_sandbox_root: lambda: None, files_api.get_security_layer: lambda: audit}
    return behaviour_client(build_app(files_api.router, "/api/files", overrides))


def _seed(root) -> None:
    """``a.txt`` (5 bytes) at the top and ``sub/b.txt`` (2 bytes) below it."""
    (root / "a.txt").write_text("hello", encoding="utf-8")
    (root / "sub").mkdir()
    (root / "sub" / "b.txt").write_text("hi", encoding="utf-8")


# (operation, permission asked, how to call). ``path`` is what the caller addresses.
_ENDPOINTS = [
    ("list_files", "view", lambda c, p: c.get("/api/files/list", params={"path": p})),
    (
        "upload_file",
        "upload",
        lambda c, p: c.post("/api/files/upload", files={"file": ("n.txt", b"x")}, data={"path": p}),
    ),
    ("download_file", "download", lambda c, p: c.get(f"/api/files/download/{p}")),
    ("view_file", "view", lambda c, p: c.get(f"/api/files/view/{p}")),
    ("rename_file_or_directory", "upload", lambda c, p: c.post("/api/files/rename", data={"path": p, "new_name": "z"})),
    ("preview_file", "view", lambda c, p: c.get("/api/files/preview", params={"path": p})),
    ("delete_file", "delete", lambda c, p: c.delete("/api/files/delete", params={"path": p})),
    ("create_directory", "upload", lambda c, p: c.post("/api/files/create_directory", data={"path": p, "name": "d"})),
    ("get_directory_tree", "view", lambda c, p: c.get("/api/files/tree", params={"path": p})),
    ("get_file_stats", "view", lambda c, p: c.get("/api/files/stats")),
]
_IDS = [e[0] for e in _ENDPOINTS]


@pytest.mark.parametrize(("operation", "permission", "call"), _ENDPOINTS, ids=_IDS)
def test_a_caller_without_permission_gets_403_and_the_sandbox_is_untouched(
    client, auth, root, operation, permission, call
) -> None:
    auth.allowed = False

    response = call(client, "a.txt")

    assert response.status_code == 403
    assert response.json()["detail"].startswith("Insufficient permissions")
    assert auth.asked == [permission]
    assert list(root.iterdir()) == []


@pytest.mark.parametrize(("operation", "permission", "call"), _ENDPOINTS, ids=_IDS)
def test_a_failing_dependency_is_a_fixed_500_envelope_that_never_leaks(
    client, auth, operation, permission, call
) -> None:
    auth.error = RuntimeError(LEAK)

    response = call(client, "a.txt")

    assert_error_envelope(response, 500, "server_error", operation, prefix="FILES")


@pytest.mark.parametrize(("operation", "permission", "call"), _ENDPOINTS[:-1], ids=_IDS[:-1])
def test_a_traversing_path_is_refused_with_400(client, root, operation, permission, call) -> None:
    response = call(client, "~root")

    assert response.status_code == 400
    assert response.json() == {"detail": _TRAVERSAL}
    assert list(root.iterdir()) == []


# --------------------------------------------------------------------- GET /list


def test_list_returns_the_directories_first_then_files_with_totals(client, root) -> None:
    _seed(root)

    body = client.get("/api/files/list").json()

    assert [f["name"] for f in body["files"]] == ["sub", "a.txt"]
    assert [f["path"] for f in body["files"]] == ["sub", "a.txt"]
    assert (body["current_path"], body["parent_path"]) == ("", None)
    assert (body["total_files"], body["total_directories"], body["total_size"]) == (1, 1, 5)
    assert body["files"][1]["mime_type"] == "text/plain"


def test_list_of_a_subdirectory_reports_its_parent(client, root) -> None:
    _seed(root)

    body = client.get("/api/files/list", params={"path": "sub"}).json()

    assert [f["name"] for f in body["files"]] == ["b.txt"]
    assert (body["current_path"], body["parent_path"]) == ("sub", "")


@pytest.mark.parametrize(
    ("path", "status", "detail"), [("nope", 404, ERR_DIRECTORY_NOT_FOUND), ("a.txt", 400, _NOT_A_DIR)]
)
def test_list_refuses_a_missing_or_non_directory_path(client, root, path, status, detail) -> None:
    _seed(root)

    response = client.get("/api/files/list", params={"path": path})

    assert (response.status_code, response.json()) == (status, {"detail": detail})


def test_list_refuses_a_parent_reference(client) -> None:
    response = client.get("/api/files/list", params={"path": "../outside"})

    assert (response.status_code, response.json()) == (400, {"detail": _TRAVERSAL})


# --------------------------------------------------------------------- POST /upload


def test_upload_stores_the_file_and_audits_it(client, root, audit) -> None:
    response = client.post("/api/files/upload", files={"file": ("a.txt", b"hello\n")}, data={"path": "docs"})

    body = response.json()
    assert response.status_code == 200, response.text
    assert (root / "docs" / "a.txt").read_bytes() == b"hello\n"
    assert (body["success"], body["message"]) == (True, "File 'a.txt' uploaded successfully")
    assert body["file_info"]["path"] == "docs/a.txt"
    assert body["upload_id"].startswith("upload_")
    assert audit.audit_log.call_args.args[:3] == ("file.upload", "alice", "success")


@pytest.mark.parametrize(
    ("name", "body", "status", "detail"),
    [
        ("run.exe", b"x", 400, "File type not allowed"),
        ("page.txt", b"<script>alert(1)</script>", 400, "File content contains potentially dangerous elements"),
    ],
)
def test_upload_refuses_a_disallowed_type_or_dangerous_content(client, root, name, body, status, detail) -> None:
    response = client.post("/api/files/upload", files={"file": (name, body)}, data={"path": ""})

    assert (response.status_code, response.json()) == (status, {"detail": detail})
    assert list(root.iterdir()) == []


def test_upload_refuses_an_oversized_file(client, root, monkeypatch) -> None:
    monkeypatch.setattr(files_api, "MAX_FILE_SIZE", 4)

    response = client.post("/api/files/upload", files={"file": ("big.txt", b"0123456789")}, data={"path": ""})

    assert response.status_code == 413
    assert "too large" in response.json()["detail"].lower()
    assert list(root.iterdir()) == []


def test_upload_refuses_an_existing_file_unless_overwrite_is_sent(client, root) -> None:
    (root / "a.txt").write_text("old", encoding="utf-8")

    refused = client.post("/api/files/upload", files={"file": ("a.txt", b"new")}, data={"path": ""})
    kept = (root / "a.txt").read_bytes()
    allowed = client.post(
        "/api/files/upload", files={"file": ("a.txt", b"new")}, data={"path": "", "overwrite": "true"}
    )

    assert refused.status_code == 409
    assert "already exists" in refused.json()["detail"]
    assert kept == b"old"
    assert allowed.status_code == 200
    assert (root / "a.txt").read_bytes() == b"new"


# --------------------------------------------------------------------- GET /download, /view, /preview


def test_download_returns_the_file_bytes_as_an_attachment_and_audits(client, root, audit) -> None:
    _seed(root)

    response = client.get("/api/files/download/sub/b.txt")

    assert response.status_code == 200
    assert response.content == b"hi"
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("attachment") and "b.txt" in disposition
    assert audit.audit_log.call_args.args[:3] == ("file.download", "alice", "success")


@pytest.mark.parametrize("operation", ["download", "view", "preview"])
@pytest.mark.parametrize(
    ("name", "status", "detail"), [("nope.txt", 404, ERR_FILE_NOT_FOUND), ("sub", 400, _NOT_A_FILE)]
)
def test_a_file_read_refuses_a_missing_path_or_a_directory(client, root, operation, name, status, detail) -> None:
    _seed(root)
    url = f"/api/files/{operation}/{name}" if operation != "preview" else f"/api/files/preview?path={name}"

    response = client.get(url)

    assert (response.status_code, response.json()) == (status, {"detail": detail})


def test_view_returns_the_text_content_and_info(client, root) -> None:
    _seed(root)

    body = client.get("/api/files/view/a.txt").json()

    assert (body["content"], body["is_text"]) == ("hello", True)
    assert (body["file_info"]["name"], body["file_info"]["path"], body["file_info"]["size"]) == ("a.txt", "a.txt", 5)


def test_view_of_a_binary_file_returns_info_without_content(client, root) -> None:
    (root / "p.png").write_bytes(b"\x89PNG\x00")

    body = client.get("/api/files/view/p.png").json()

    assert (body["content"], body["is_text"]) == (None, False)
    assert body["file_info"]["mime_type"] == "image/png"


def test_preview_of_text_carries_the_content_and_the_download_url(client, root) -> None:
    _seed(root)

    body = client.get("/api/files/preview", params={"path": "a.txt"}).json()

    assert body == {
        "type": "text",
        "url": "/api/files/download/a.txt",
        "content": "hello",
        "mime_type": "text/plain",
        "size": 5,
        "name": "a.txt",
    }


@pytest.mark.parametrize(
    ("name", "data", "kind"),
    [("p.png", b"\x89PNG", "image"), ("d.pdf", b"%PDF", "pdf"), ("x.txt", b"\xff\xfe", "binary")],
)
def test_preview_classifies_the_file_kind_without_content_for_non_text(client, root, name, data, kind) -> None:
    (root / name).write_bytes(data)

    body = client.get("/api/files/preview", params={"path": name}).json()

    assert (body["type"], body["content"]) == (kind, None)


# --------------------------------------------------------------------- POST /rename


def test_rename_moves_the_file_and_audits_it(client, root, audit) -> None:
    _seed(root)

    response = client.post("/api/files/rename", data={"path": "a.txt", "new_name": "c.txt"})

    body = response.json()
    assert response.status_code == 200, response.text
    assert body["message"] == "Successfully renamed to 'c.txt'"
    assert (body["item_info"]["name"], body["item_info"]["path"]) == ("c.txt", "c.txt")
    assert (root / "c.txt").read_text(encoding="utf-8") == "hello"
    assert not (root / "a.txt").exists()
    assert audit.audit_log.call_args.args[:3] == ("file_rename", "alice", "success")


@pytest.mark.parametrize(
    ("path", "new_name", "status", "detail"),
    [
        ("a.txt", "../x", 400, "Invalid file/directory name"),
        ("a.txt", "sub", 409, "A file or directory named 'sub' already exists"),
        ("nope.txt", "c.txt", 404, ERR_FILE_OR_DIR_NOT_FOUND),
    ],
)
def test_rename_refuses_an_unsafe_taken_or_missing_name(client, root, path, new_name, status, detail) -> None:
    _seed(root)

    response = client.post("/api/files/rename", data={"path": path, "new_name": new_name})

    assert (response.status_code, response.json()) == (status, {"detail": detail})
    assert (root / "a.txt").exists()


# --------------------------------------------------------------------- DELETE /delete


@pytest.mark.parametrize(
    ("target", "message"),
    [
        ("a.txt", "File 'a.txt' deleted successfully"),
        ("empty", "Directory 'empty' deleted successfully"),
        ("sub", "Directory 'sub' and all contents deleted successfully"),
    ],
)
def test_delete_removes_a_file_an_empty_directory_or_a_tree(client, root, audit, target, message) -> None:
    _seed(root)
    (root / "empty").mkdir()

    response = client.delete("/api/files/delete", params={"path": target})

    assert (response.status_code, response.json()["message"]) == (200, message)
    assert not (root / target).exists()
    assert audit.audit_log.call_args.args[:3] == ("file.delete", "alice", "success")


def test_delete_leaves_other_entries_in_place(client, root) -> None:
    _seed(root)

    client.delete("/api/files/delete", params={"path": "a.txt"})

    assert (root / "sub" / "b.txt").exists()


def test_delete_refuses_a_missing_path(client, root, audit) -> None:
    response = client.delete("/api/files/delete", params={"path": "nope.txt"})

    assert (response.status_code, response.json()) == (404, {"detail": ERR_FILE_OR_DIR_NOT_FOUND})
    audit.audit_log.assert_not_called()


# --------------------------------------------------------------------- POST /create_directory


def test_create_directory_makes_it_and_audits_it(client, root, audit) -> None:
    _seed(root)

    response = client.post("/api/files/create_directory", data={"path": "sub", "name": "deeper"})

    body = response.json()
    assert response.status_code == 200, response.text
    assert body["message"] == "Directory 'deeper' created successfully"
    assert (body["directory_info"]["name"], body["directory_info"]["path"]) == ("deeper", "sub/deeper")
    assert (root / "sub" / "deeper").is_dir()
    assert audit.audit_log.call_args.args[:3] == ("directory_create", "alice", "success")


@pytest.mark.parametrize(
    ("name", "status", "detail"),
    [("b.txt", 409, "Directory already exists"), ("../x", 400, "Invalid directory name")],
)
def test_create_directory_refuses_an_existing_or_unsafe_name(client, root, name, status, detail) -> None:
    _seed(root)

    # A non-empty parent: the required Form(...) reads "" as missing and answers 422 before the handler runs.
    response = client.post("/api/files/create_directory", data={"path": "sub", "name": name})

    assert (response.status_code, response.json()) == (status, {"detail": detail})
    assert sorted(p.name for p in root.iterdir()) == ["a.txt", "sub"]
    assert sorted(p.name for p in (root / "sub").iterdir()) == ["b.txt"]


# --------------------------------------------------------------------- GET /tree


def test_tree_nests_directories_before_files_with_relative_paths(client, root) -> None:
    _seed(root)

    body = client.get("/api/files/tree").json()

    assert body["path"] == ""
    sub, a_txt = body["tree"]
    assert (sub["name"], sub["type"], sub["path"]) == ("sub", "directory", "sub")
    assert [(c["name"], c["path"], c["size"]) for c in sub["children"]] == [("b.txt", "sub/b.txt", 2)]
    assert (a_txt["name"], a_txt["type"], a_txt["size"], a_txt["extension"]) == ("a.txt", "file", 5, ".txt")


@pytest.mark.parametrize(
    ("path", "status", "detail"), [("nope", 404, ERR_DIRECTORY_NOT_FOUND), ("a.txt", 400, _NOT_A_DIR)]
)
def test_tree_refuses_a_missing_or_non_directory_path(client, root, path, status, detail) -> None:
    _seed(root)

    response = client.get("/api/files/tree", params={"path": path})

    assert (response.status_code, response.json()) == (status, {"detail": detail})


# --------------------------------------------------------------------- GET /stats


def test_stats_counts_the_sandbox_and_reports_its_limits(client, root) -> None:
    _seed(root)

    body = client.get("/api/files/stats").json()

    assert (body["total_files"], body["total_directories"], body["total_size"]) == (2, 1, 7)
    assert body["sandbox_root"] == str(root)
    assert body["max_file_size_mb"] == files_api.MAX_FILE_SIZE // (1024 * 1024)
    assert ".txt" in body["allowed_extensions"]
    assert body["allowed_extensions"] == sorted(body["allowed_extensions"])
