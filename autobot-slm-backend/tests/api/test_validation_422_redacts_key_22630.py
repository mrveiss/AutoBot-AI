# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A 422 for a malformed root-key body never echoes the submitted value (#22630).

The SLM app registers ``register_validation_error_handlers`` (``main.py``); the real ``RotationKey`` model of
``api/secrets.py`` is mounted on an app with and without it, so the contrast is the handler alone.
"""

from __future__ import annotations

import pytest
from _slm_secrets_route_loader import load_secrets_route  # tests/ is on sys.path via tests/conftest.py
from fastapi import FastAPI
from fastapi.testclient import TestClient

from autobot_shared.fastapi_validation_handlers import register_validation_error_handlers

_MARKER = "MARKER-submitted-root-key-9f3a"  # pragma: allowlist secret -- a test marker, not a key
_secrets_mod = load_secrets_route("_secrets_validation_422_test")


def _client(*, redacting: bool) -> TestClient:
    app = FastAPI()
    if redacting:
        register_validation_error_handlers(app)

    @app.post("/rotation")
    async def rotate(body: _secrets_mod.RotationKey) -> dict:
        return {"ok": True}

    return TestClient(app)


# Each body is invalid for ``RotationKey`` AND carries the marker where the default 422 puts it (in ``input``).
_BODIES = [
    {"new_key": _MARKER},  # the wrong field name: ``input`` is the whole body
    {"new_root_key": [_MARKER]},  # a wrong type: ``input`` is the list
    {"new_root_key": {"k": _MARKER}},  # a wrong type: ``input`` is the object
]


@pytest.mark.parametrize("body", _BODIES)
def test_the_default_422_echoes_the_submitted_value(body):
    """The contrast: without the handler the marker comes back, so the redaction assert below is not vacuous."""
    answer = _client(redacting=False).post("/rotation", json=body)
    assert answer.status_code == 422 and _MARKER in answer.text


@pytest.mark.parametrize("body", _BODIES)
def test_the_registered_handler_answers_422_without_the_value_and_keeps_loc_msg_type(body):
    answer = _client(redacting=True).post("/rotation", json=body)

    assert answer.status_code == 422
    assert _MARKER not in answer.text
    errors = answer.json()["detail"]
    assert errors and all({"loc", "msg", "type"} == set(e) for e in errors)
    assert errors[0]["loc"][0] == "body" and errors[0]["msg"]


def test_the_slm_app_registers_the_handler():
    import ast
    from pathlib import Path

    tree = ast.parse((Path(__file__).resolve().parents[2] / "main.py").read_text(encoding="utf-8"))
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "register_validation_error_handlers"
    ]
    assert calls and calls[0].args[0].id == "app"
