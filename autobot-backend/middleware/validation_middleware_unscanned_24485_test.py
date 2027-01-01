# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
The fields ValidationMiddleware does not pattern-check (#24485).

Each declared field arrives unchanged; every other field of the same body, every other route and every
other form of a path is checked as before; and every declaration names a route the registry mounts.
"""

from __future__ import annotations

import importlib
import re

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from autobot_shared.api_routing.router_routes import effective_routes
from autobot_shared.auth import connector_auth
from middleware import validation_middleware
from middleware.validation_middleware import (
    _CONNECTOR_SECRET_KEYS,
    _UNSCANNED_FIELDS,
    ValidationMiddleware,
    _scan_body_strings,
    _unscanned_fields,
)

# ---------------------------------------------------------------------------
# #24485: the value of a secret is not pattern-checked; everything else is
# ---------------------------------------------------------------------------

_SECRET_ROUTES = (
    ("POST", "/api/secrets/"),
    ("PUT", "/api/secrets/abc-123"),
    ("POST", "/api/v2/secrets"),
    ("POST", "/api/v2/secrets/system"),
    ("PUT", "/api/v2/secrets/abc-123"),
    ("PUT", "/api/v2/secrets/system/abc-123"),
)
_PASSWORDS = ("pw;rm x", "pw../x")


def _private_key_text() -> str:
    """A key-shaped value with line breaks, built from words so that secret scanners pass over it."""
    marker = " ".join(("OPENSSH", "PRIVATE", "KEY"))
    dashes = "-" * 5
    return "\n".join((f"{dashes}BEGIN {marker}{dashes}", "x" * 40, f"{dashes}END {marker}{dashes}", ""))


def _echo_client(method: str, path: str) -> TestClient:
    """A client whose one route at *path* answers with the body it received."""
    app = FastAPI()
    app.add_middleware(ValidationMiddleware)

    async def echo(request: Request) -> dict:
        return await request.json()

    app.add_api_route(path, echo, methods=[method])
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize(("method", "path"), _SECRET_ROUTES)
@pytest.mark.parametrize("value", (_private_key_text(), *_PASSWORDS))
def test_a_secret_value_arrives_unchanged(method: str, path: str, value: str) -> None:
    body = {"name": "deploy-key", "description": "a key", "value": value}
    response = _echo_client(method, path).request(method, path, json=body)
    assert response.status_code == 200 and response.json() == body


@pytest.mark.parametrize("value", (_private_key_text(), *_PASSWORDS))
def test_contrast_the_same_value_on_another_route_is_refused(value: str) -> None:
    response = _echo_client("POST", "/api/other").post("/api/other", json={"value": value})
    assert response.status_code == 400 and value not in response.text


@pytest.mark.parametrize(("method", "path"), _SECRET_ROUTES)
@pytest.mark.parametrize(
    "body",
    (
        {"name": "a;rm x", "value": "x"},
        {"description": "../x", "value": "x"},
        {"metadata": {"value": "../x"}},
        {"credentials": {"value": "../x"}},
        {"Value": "../x"},
        {"value": ["../x"]},
        {"value": {"value": "../x"}},
        [{"value": "../x"}],
    ),
)
def test_the_rest_of_the_same_body_is_still_checked(method: str, path: str, body: object) -> None:
    assert _echo_client(method, path).request(method, path, json=body).status_code == 400


def test_the_value_is_in_no_answer_and_no_log_line(monkeypatch: pytest.MonkeyPatch) -> None:
    logged: list[str] = []
    monkeypatch.setattr(validation_middleware.logger, "warning", lambda text, *args: logged.append(text % args))
    body = {"name": "../x", "value": "marker-value;rm x"}
    response = _echo_client("POST", "/api/secrets/").post("/api/secrets/", json=body)
    assert response.status_code == 400 and "marker-value" not in response.text
    assert len(logged) == 1 and "marker-value" not in logged[0]


def test_the_query_string_of_a_secrets_route_is_still_checked() -> None:
    client = _echo_client("POST", "/api/secrets/")
    assert client.post("/api/secrets/", params={"chat_id": "../x"}, json={"value": "x"}).status_code == 400


def test_the_size_limit_applies_to_a_secret_value() -> None:
    body = {"value": "x" * (1024 * 1024)}
    assert _echo_client("POST", "/api/secrets/").post("/api/secrets/", json=body).status_code == 413


@pytest.mark.parametrize(
    ("method", "path"),
    (
        ("POST", "/api/secrets"),
        ("POST", "/api/secrets//"),
        ("POST", "//api/secrets/"),
        ("POST", "/api//secrets/"),
        ("POST", "/API/secrets/"),
        ("POST", "/api/Secrets/"),
        ("POST", "/api/secrets/\n"),
        ("POST", "/api/secrets/transfer"),
        ("PATCH", "/api/secrets/abc"),
        ("PUT", "/api/secrets/"),
        ("PUT", "/api/secrets/abc/"),
        ("PUT", "/api/secrets/abc/more"),
        ("PUT", "/api/secrets/.."),
        ("PUT", "/api/secrets/abc%2Fmore"),
        ("PUT", "/api/secrets/abc?x"),
        ("PUT", "/api/secrets/abc\n"),
        ("POST", "/api/v2/secrets/"),
        ("POST", "/api/v2/secrets/abc/share"),
        ("POST", "/prefix/api/secrets/"),
    ),
)
def test_a_path_variant_gets_the_whole_check(method: str, path: str) -> None:
    assert _unscanned_fields(method, path) == {}


def test_a_declaration_can_leave_out_one_pattern_only() -> None:
    free_text = {("description",): frozenset({"path_traversal"})}
    assert _scan_body_strings({"description": "see ../x"}, free_text) is None
    assert _scan_body_strings({"description": "see ../x; rm y"}, free_text) == "command_injection"
    assert _scan_body_strings({"title": "see ../x"}, free_text) == "path_traversal"


_PASSWORD_ROUTES = (
    ("/api/auth/login", "password"),
    ("/api/auth/signup", "password"),
    ("/api/auth/change-password", "current_password"),
    ("/api/auth/change-password", "new_password"),
    ("/api/user-management/users", "password"),
    ("/api/user-management/users/abc-123/change-password", "current_password"),
    ("/api/user-management/users/abc-123/change-password", "new_password"),
    ("/api/chat/sessions/abc-123/share-link", "password"),
    ("/api/chat/shared/abc-123/access", "password"),
)
_REFUSED_ELSEWHERE = ("Abcdef1--", "pw;rm x", "pw../x")


@pytest.mark.parametrize(("path", "field"), _PASSWORD_ROUTES)
@pytest.mark.parametrize("text", _REFUSED_ELSEWHERE)
def test_a_declared_password_arrives_unchanged(path: str, field: str, text: str) -> None:
    body = {"username": "alice", field: text}
    response = _echo_client("POST", path).post(path, json=body)
    assert response.status_code == 200 and response.json() == body


@pytest.mark.parametrize(("path", "field"), _PASSWORD_ROUTES)
@pytest.mark.parametrize("neighbour", ("username", "email", "display_name"))
@pytest.mark.parametrize("text", _REFUSED_ELSEWHERE)
def test_a_field_beside_a_password_is_still_checked(path: str, field: str, neighbour: str, text: str) -> None:
    client = _echo_client("POST", path)
    assert client.post(path, json={field: text, neighbour: text}).status_code == 400
    assert client.post(path, json={"user": {field: text}}).status_code == 400


@pytest.mark.parametrize("path", ("/api/elevation/authorize", "/api/auth/validate", "/api/auth/login/x"))
def test_a_password_on_an_undeclared_route_is_still_checked(path: str) -> None:
    response = _echo_client("POST", path).post(path, json={"password": _REFUSED_ELSEWHERE[1]})
    assert response.status_code == 400 and _REFUSED_ELSEWHERE[1] not in response.text


@pytest.mark.parametrize(("path", "field"), _PASSWORD_ROUTES)
def test_a_refused_password_request_logs_no_value(path: str, field: str, monkeypatch: pytest.MonkeyPatch) -> None:
    logged: list[str] = []
    monkeypatch.setattr(validation_middleware.logger, "warning", lambda text, *args: logged.append(text % args))
    response = _echo_client("POST", path).post(path, json={field: "marker-value;rm x", "username": "../x"})
    assert response.status_code == 400 and "marker-value" not in response.text
    assert len(logged) == 1 and "marker-value" not in logged[0]


# ---------------------------------------------------------------------------
# Stored secrets outside the secrets routes, and connector credentials
# ---------------------------------------------------------------------------

_STORED_FIELDS = (
    ("POST", "/api/llc/secrets/abc-123", "value"),
    ("POST", "/api/user/provider-credentials", "api_key"),
    ("POST", "/api/whatsapp/config", "app_secret"),
    ("POST", "/api/whatsapp/config", "verify_token"),
)
_CREDENTIAL_ROUTES = (
    ("POST", "/api/secrets/"),
    ("PUT", "/api/secrets/abc-123"),
    ("POST", "/api/mcp/external_servers"),
    ("PUT", "/api/mcp/external_servers/abc-123"),
)


@pytest.mark.parametrize(("method", "path", "field"), _STORED_FIELDS)
def test_a_stored_field_arrives_unchanged_and_its_neighbours_are_checked(method: str, path: str, field: str) -> None:
    client = _echo_client(method, path)
    for text in _REFUSED_ELSEWHERE:
        body = {"name": "deploy", field: text}
        response = client.request(method, path, json=body)
        assert response.status_code == 200 and response.json() == body
        for other in ("name", "description", "base_url", "access_token"):
            assert client.request(method, path, json={field: text, other: text}).status_code == 400


@pytest.mark.parametrize(("method", "path"), _CREDENTIAL_ROUTES)
@pytest.mark.parametrize("key", _CONNECTOR_SECRET_KEYS)
def test_a_stored_connector_credential_arrives_unchanged(method: str, path: str, key: str) -> None:
    body = {"name": "wiki", "credentials": {key: _REFUSED_ELSEWHERE[1]}}
    response = _echo_client(method, path).request(method, path, json=body)
    assert response.status_code == 200 and response.json() == body


@pytest.mark.parametrize(("method", "path"), _CREDENTIAL_ROUTES)
@pytest.mark.parametrize("key", ("connection_string", "token_url", "username", "header", "client_id", "other"))
def test_any_other_credential_key_is_still_checked(method: str, path: str, key: str) -> None:
    body = {"credentials": {key: _REFUSED_ELSEWHERE[1]}}
    assert _echo_client(method, path).request(method, path, json=body).status_code == 400


def test_the_declared_credential_keys_are_the_auth_types_sensitive_fields() -> None:
    """A new sensitive field fails here until someone decides whether it is only stored."""
    sensitive = set().union(*(cls.__sensitive_fields__ for cls in connector_auth._AUTH_TYPES_BY_NAME.values()))
    assert set(_CONNECTOR_SECRET_KEYS) == sensitive - {"connection_string"}


@pytest.mark.parametrize(
    ("method", "path"), (("POST", "/api/workflow-secrets"), ("PUT", "/api/workflow-secrets/deploy.key_1"))
)
def test_a_workflow_secret_value_is_still_checked(method: str, path: str) -> None:
    """Not declared: a workflow step later uses the stored value, so it does not meet the rule for a declaration."""
    response = _echo_client(method, path).request(method, path, json={"value": _REFUSED_ELSEWHERE[1]})
    assert response.status_code == 400


# ---------------------------------------------------------------------------
# Every declaration names a mounted route
# ---------------------------------------------------------------------------

_DECLARING_ROUTERS = (
    "auth",
    "user_management",
    "user_provider_credentials",
    "mcp_external_servers",
    "secrets",
    "envelope_secrets",
    "chat_shared_links",
    "llc",
    "whatsapp",
)


def _mounted_routes() -> list[tuple[str, str]]:
    """(method, path) of the declaring routers, at the prefixes the router registry mounts them on."""
    from initialization.router_registry.core_routers import load_core_routers
    from initialization.router_registry.feature_routers import FEATURE_ROUTER_CONFIGS
    from initialization.router_registry.integration_routers import INTEGRATION_ROUTER_CONFIGS

    mounts = {name: (router, prefix) for router, prefix, _tags, name in load_core_routers()}
    for module, prefix, _tags, name in (*FEATURE_ROUTER_CONFIGS, *INTEGRATION_ROUTER_CONFIGS):
        if name in _DECLARING_ROUTERS:
            mounts[name] = (importlib.import_module(module).router, prefix)
    return [
        (method, f"/api{prefix}" + re.sub(r"\{[^}]+\}", "abc-123", mounted.path))
        for router, prefix in (mounts[name] for name in _DECLARING_ROUTERS)
        for mounted in effective_routes(router)
        for method in mounted.methods
    ]


def test_every_declared_route_is_one_the_registry_mounts() -> None:
    served = _mounted_routes()
    for entry in _UNSCANNED_FIELDS:
        assert any(method == entry.method and entry.path.fullmatch(path) for method, path in served), entry
