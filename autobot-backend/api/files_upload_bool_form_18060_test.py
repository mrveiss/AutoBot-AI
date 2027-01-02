# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""An omitted bool Form field keeps its declared default on /upload (#18060).

fastapi 0.162 changed how an omitted bool form field is parsed, so every bool
``Form`` parameter must state its default explicitly. ``overwrite`` is the one
on the file-upload route; a client that does not send it (the common case)
must get ``False`` and not a 422 for a missing required field.
"""

import inspect
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI, Form, HTTPException
from fastapi.testclient import TestClient

from api import files
from api.files import ensure_sandbox_root, get_security_layer, router


def _upload_route():
    return next(r for r in router.routes if getattr(r, "path", "").endswith("/upload"))


def test_overwrite_is_an_optional_form_field_defaulting_to_false():
    params = {p.name: p for p in _upload_route().dependant.body_params}
    assert "overwrite" in params
    assert params["overwrite"].field_info.is_required() is False
    assert params["overwrite"].field_info.default is False


@pytest.fixture
def written(monkeypatch, tmp_path) -> list:
    """Auth and file I/O under the test's control; records the ``overwrite`` the handler passes to the write."""
    seen: list = []

    async def _write(_target, _content, overwrite):
        seen.append(overwrite)
        raise HTTPException(status_code=418, detail="stop at the write")

    auth = MagicMock()
    auth.check_file_permissions = AsyncMock(return_value=(True, {"username": "user"}))
    monkeypatch.setattr(files, "get_auth_middleware", lambda: auth)
    monkeypatch.setattr(files, "sandbox_root", lambda: tmp_path)
    monkeypatch.setattr(files, "_write_upload_file", _write)
    return seen


def _post_without_overwrite(app: FastAPI):
    app.dependency_overrides[ensure_sandbox_root] = lambda: None
    app.dependency_overrides[get_security_layer] = lambda: MagicMock()
    client = TestClient(app, raise_server_exceptions=False)
    return client.post("/files/upload", files={"file": ("a.txt", b"x\n")}, data={"path": ""})


def test_omitting_overwrite_reaches_the_handler_as_false(written):
    app = FastAPI()
    app.include_router(router, prefix="/files")
    response = _post_without_overwrite(app)
    assert written == [False], f"the write was not reached with False: {response.status_code} {response.text}"


def test_a_required_overwrite_never_reaches_the_handler(written):
    """Contrast: the same handler with ``overwrite`` declared required is refused by validation."""
    signature = inspect.signature(files.upload_file)
    parameters = [p.replace(default=Form(...)) if p.name == "overwrite" else p for p in signature.parameters.values()]

    async def _required(**kwargs):
        return await files.upload_file(**kwargs)

    _required.__signature__ = signature.replace(parameters=parameters, return_annotation=inspect.Signature.empty)
    app = FastAPI()
    app.add_api_route("/files/upload", _required, methods=["POST"])
    response = _post_without_overwrite(app)
    assert response.status_code == 422
    assert [e["loc"][-1] for e in response.json()["detail"]] == ["overwrite"]
    assert written == []
