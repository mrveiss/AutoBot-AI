# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A file handler reads the sandbox root ONCE: validation and ``relative_to`` use the same root (#22259).

``sandbox_root()`` is resolved per call, so a handler that calls it twice can validate against one root and
compute the relative path against another (a 500). Here the root changes after the request's first two reads
(the router dependency, then the handler); a handler that reads it a third time gets an unrelated directory.
"""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.files as files_api

_READS_BEFORE_THE_ROOT_MOVES = 2  # ensure_sandbox_root dependency + the handler's own single read


@pytest.fixture
def client(monkeypatch, tmp_path):
    real, elsewhere, calls = tmp_path / "real", tmp_path / "elsewhere", []
    real.mkdir()
    elsewhere.mkdir()
    (real / "a.txt").write_text("hi\n", encoding="utf-8")
    (real / "sub").mkdir()

    def _moving_root():
        calls.append(1)
        return real if len(calls) <= _READS_BEFORE_THE_ROOT_MOVES else elsewhere

    async def _allowed(_request, _permission):
        return True, {"username": "tester", "role": "admin"}

    monkeypatch.setattr(files_api, "sandbox_root", _moving_root)
    monkeypatch.setattr(files_api, "get_auth_middleware", lambda: SimpleNamespace(check_file_permissions=_allowed))
    app = FastAPI()
    app.state.security_layer = SimpleNamespace(audit_log=lambda *a, **k: None)
    app.include_router(files_api.router, prefix="/api/files")
    return TestClient(app, raise_server_exceptions=False)


def test_rename_returns_the_relative_path_when_the_root_moves(client, tmp_path):
    response = client.post("/api/files/rename", data={"path": "a.txt", "new_name": "b.txt"})
    assert response.status_code == 200, response.text
    assert (tmp_path / "real" / "b.txt").exists()
    assert response.json()["item_info"]["path"] == "b.txt"


def test_create_directory_succeeds_when_the_root_moves(client, tmp_path):
    response = client.post("/api/files/create_directory", data={"path": "sub", "name": "new"})
    assert response.status_code == 200, response.text
    assert (tmp_path / "real" / "sub" / "new").is_dir()


def test_view_succeeds_when_the_root_moves(client):
    response = client.get("/api/files/view/a.txt")
    assert response.status_code == 200, response.text


def test_preview_succeeds_when_the_root_moves(client):
    response = client.get("/api/files/preview", params={"path": "a.txt"})
    assert response.status_code == 200, response.text
