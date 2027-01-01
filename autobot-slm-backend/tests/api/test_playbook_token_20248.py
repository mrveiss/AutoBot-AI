# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#20248: the playbooks' service token opens the routes they call, and nothing else.

The REAL gates run over HTTP on paths spelled as the SLM serves them, each behind the router gate and
the route's own ``get_current_user``, as the real routers are. The audit write is stood in for.
"""

import asyncio
import logging
import re
import secrets
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import fastapi
import jinja2
import pytest
import yaml
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _real_auth_import import load_real_auth  # noqa: E402

from autobot_shared import slm_playbook_token as tokens  # noqa: E402

_SECRET = secrets.token_hex(32)
_auth = load_real_auth(_SECRET)
_ACCESS = _auth.playbook_principal.__globals__
_ROUTES = _ACCESS["PLAYBOOK_ROUTES"]
_ANSIBLE = Path(__file__).resolve().parents[2] / "ansible"

#: Routes the token must not open: login's own, users, secrets, approvals, actions next to allowed ones.
_REFUSED = (
    ("GET", "/api/auth/me"),
    ("POST", "/api/auth/refresh"),
    ("GET", "/api/secrets"),
    ("POST", "/api/slm-users"),
    ("POST", "/api/approvals/a1/approve"),
    ("GET", "/api/nodes"),
    ("POST", "/api/nodes/n1/decommission"),
    ("DELETE", "/api/nodes/n1/vnc-credentials"),
    ("POST", "/api/code-sync/fleet/sync"),
    ("POST", "/api/code-source/assign"),
)


def _concrete(path: str) -> str:
    return re.sub(r"\{\w+\}", "n1", path)


def _client() -> TestClient:
    app = fastapi.FastAPI()
    for method, path in (*_ROUTES, *_REFUSED):

        def handler(user: dict = fastapi.Depends(_auth.get_current_user)) -> dict:
            return {"sub": user["sub"]}

        app.add_api_route(
            _concrete(path),
            handler,
            methods=[method],
            dependencies=[fastapi.Depends(_auth.require_service_management_or_internal)],
        )
    return TestClient(app)


@pytest.fixture(autouse=True)
def audit():
    with (
        patch.dict(_ACCESS, {"_audit": AsyncMock()}),
        patch.object(_auth._permission_gate, "_wire_rbac", lambda: None),
    ):
        yield _ACCESS["_audit"]


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize(("method", "path"), _ROUTES)
def test_a_playbook_route_accepts_the_token_and_records_it_once(method, path, audit) -> None:
    response = _client().request(method, _concrete(path), headers=_bearer(tokens.mint_token(_SECRET)))
    assert response.status_code == 200, response.text
    assert response.json() == {"sub": "service:slm-playbook"}
    assert audit.await_count == 1


@pytest.mark.parametrize(("method", "path"), _REFUSED)
def test_every_other_route_refuses_it(method, path, audit) -> None:
    response = _client().request(method, path, headers=_bearer(tokens.mint_token(_SECRET)))
    assert response.status_code == 401, response.text
    assert audit.await_count == 0


def test_expired_and_tampered_tokens_are_refused(monkeypatch) -> None:
    good = tokens.mint_token(_SECRET)
    monkeypatch.setattr(tokens, "token_ttl_seconds", lambda: -60)
    for bad in (tokens.mint_token(_SECRET), good[:-4] + "AAAA", tokens.mint_token(secrets.token_hex(32))):
        assert _client().post("/api/nodes", headers=_bearer(bad)).status_code == 401


def test_the_session_decoder_the_websockets_use_refuses_it() -> None:
    assert asyncio.run(_auth.auth_service.decode_token_async(tokens.mint_token(_SECRET))) is None


def test_a_request_that_cannot_be_recorded_does_not_proceed(audit) -> None:
    audit.side_effect = fastapi.HTTPException(503, "audit down")
    assert _client().post("/api/nodes", headers=_bearer(tokens.mint_token(_SECRET))).status_code == 503


def test_neither_the_token_nor_the_secret_is_logged(caplog, monkeypatch) -> None:
    good = tokens.mint_token(_SECRET)
    monkeypatch.setattr(tokens, "token_ttl_seconds", lambda: -60)
    expired = tokens.mint_token(_SECRET)
    with caplog.at_level(logging.DEBUG):
        _client().post("/api/nodes", headers=_bearer(good))
        _client().get("/api/secrets", headers=_bearer(good))
        _client().post("/api/nodes", headers=_bearer(expired))
    assert "not a playbook route" in caplog.text  # the control: what was logged was captured
    for value in (_SECRET, good, expired, good.split(".")[2]):
        assert value not in caplog.text


def _token_requests():
    """``(file, method, url)`` of every ansible task that sends the service token."""

    def walk(node):
        if isinstance(node, list):
            for item in node:
                yield from walk(item)
        elif isinstance(node, dict):
            yield node
            for key in ("block", "rescue", "always", "tasks", "pre_tasks", "post_tasks"):
                yield from walk(node.get(key, []))

    for path in sorted(_ANSIBLE.rglob("*.yml")):
        text = path.read_text(encoding="utf-8")
        if "slm_api_token" not in text and "_slm_api_mint" not in text:
            continue
        for task in walk(yaml.safe_load(text)):
            args = task.get("uri") or task.get("ansible.builtin.uri")
            if args and "Bearer" in str(args.get("headers", "")):
                yield path.name, args.get("method", "GET"), args["url"]


def test_every_request_a_playbook_sends_the_token_on_is_in_the_grant() -> None:
    sent = list(_token_requests())
    assert len(sent) >= 9, f"the sweep found too few requests to judge: {sent}"
    for name, method, url in sent:
        for kind in ("vnc-credentials", "rdp-credentials"):
            served = re.sub(r"\{\{\s*node_credentials_path\s*\}\}", kind, url)
            served = "/api/" + re.sub(r"\{\{.*?\}\}", "x", served.split("/api/", 1)[1])
            assert _ACCESS["route_accepts"](method, served), f"{name}: {method} {served} is not a playbook route"


def _login_runs(today: str, token: str) -> bool:
    """Whether the shared task file's password login runs on *today* with *token* already held."""
    tasks = yaml.safe_load((_ANSIBLE / "_shared" / "tasks" / "slm_api_auth.yml").read_text(encoding="utf-8"))
    login = next(t for t in tasks if "Log in with the admin password" in t["name"])
    env = jinja2.Environment(autoescape=False)  # noqa: S701 - a condition, not markup
    env.filters["strftime"] = lambda _format: today
    return all(env.compile_expression(expr)(slm_api_token=token) for expr in login["when"])


def test_the_password_login_is_only_a_transition_with_an_end_date() -> None:
    assert _login_runs("2027-01-02", token="")
    assert not _login_runs("2027-01-02", token="accepted")
    assert not _login_runs("2027-04-01", token="")
