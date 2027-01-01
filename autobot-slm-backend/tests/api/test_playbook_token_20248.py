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
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import fastapi
import jinja2
import pytest
import yaml
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _real_auth_import import load_real_auth  # noqa: E402
from repo_tests._ansible_tasks import eval_when, load_tasks, named, when_of  # noqa: E402

from autobot_shared import slm_playbook_token as tokens  # noqa: E402
from middleware import install_middleware  # noqa: E402
from middleware.playbook_audit_result import PlaybookAuditResultMiddleware  # noqa: E402

_SECRET = secrets.token_hex(32)
_auth = load_real_auth(_SECRET)
_ACCESS = _auth.playbook_principal.__globals__
_REAL_AUDIT = _ACCESS["_audit"]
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


def test_expired_and_tampered_tokens_are_refused() -> None:
    good = tokens.mint_token(_SECRET)
    for bad in (
        tokens.mint_token(_SECRET, ttl_seconds=-60),
        good[:-4] + "AAAA",
        tokens.mint_token(secrets.token_hex(32)),
    ):
        assert _client().post("/api/nodes", headers=_bearer(bad)).status_code == 401


def test_a_genuine_token_on_another_route_is_refused_and_recorded_once(audit) -> None:
    response = _client().get("/api/secrets", headers=_bearer(tokens.mint_token(_SECRET)))
    assert response.status_code == 401
    assert audit.await_count == 1
    assert audit.await_args.args[2] == "playbook_token_refused_off_allow_list"


def test_the_row_carries_the_address_and_is_not_a_success() -> None:
    written = AsyncMock(return_value=SimpleNamespace(log_id="row1"))
    modules = {
        "api.security": SimpleNamespace(create_audit_log=written),
        "config": SimpleNamespace(settings=SimpleNamespace(trusted_proxies=[])),
        "services.database": SimpleNamespace(db_service=SimpleNamespace(session=MagicMock())),
    }
    request = MagicMock(method="POST", scope={"path": "/api/nodes"}, headers={}, client=SimpleNamespace(host="peer"))
    with patch.dict(sys.modules, modules):
        assert asyncio.run(_REAL_AUDIT(request, {"jti": "j"}, "playbook_token_presented", "d")) == "row1"
    assert written.await_args.kwargs["ip_address"] == "peer"
    assert written.await_args.kwargs["success"] is False


@pytest.mark.parametrize(("answer", "success"), ((200, True), (403, False), (500, False)))
def test_the_answer_is_added_to_the_row(answer, success) -> None:
    app = fastapi.FastAPI()
    app.add_middleware(PlaybookAuditResultMiddleware)

    @app.get("/x")
    def handler(request: fastapi.Request) -> fastapi.Response:
        request.state.playbook_audit_id = "row1"
        return fastapi.Response(status_code=answer)

    session = MagicMock()
    session.__aenter__.return_value.execute = AsyncMock()
    database = SimpleNamespace(db_service=SimpleNamespace(session=MagicMock(return_value=session)))
    with patch.dict(sys.modules, {"services.database": database, "models.database": MagicMock()}):
        with patch.dict(_ACCESS, {"update": MagicMock()}):
            TestClient(app).get("/x")
            values = _ACCESS["update"].return_value.where.return_value.values
    assert values.call_args.kwargs == {"response_status": answer, "success": success}


def test_the_apps_own_middleware_stack_records_the_answer(audit) -> None:
    audit.return_value = "row1"
    app = fastapi.FastAPI()
    install_middleware(app, cors_origins=[])

    @app.post("/api/nodes")
    def handler(user: dict = fastapi.Depends(_auth.get_current_user)) -> dict:
        return {"sub": user["sub"]}

    with patch.dict(_ACCESS, {"record_playbook_result": AsyncMock()}):
        assert TestClient(app).post("/api/nodes", headers=_bearer(tokens.mint_token(_SECRET))).status_code == 200
        _ACCESS["record_playbook_result"].assert_awaited_once_with("row1", 200)


def test_the_session_decoder_the_websockets_use_refuses_it() -> None:
    assert asyncio.run(_auth.auth_service.decode_token_async(tokens.mint_token(_SECRET))) is None


def test_a_request_that_cannot_be_recorded_does_not_proceed(audit) -> None:
    audit.side_effect = fastapi.HTTPException(503, "audit down")
    assert _client().post("/api/nodes", headers=_bearer(tokens.mint_token(_SECRET))).status_code == 503


def test_neither_the_token_nor_the_secret_is_logged(caplog) -> None:
    good = tokens.mint_token(_SECRET)
    expired = tokens.mint_token(_SECRET, ttl_seconds=-60)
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


def _login_runs(probe: dict, health: dict) -> bool:
    """Whether the shared task file's password login runs after these answers, by its own expressions."""
    tasks = load_tasks(_ANSIBLE / "_shared" / "tasks" / "slm_api_auth.yml")
    decide = named(tasks, "Decide whether this is an SLM")["ansible.builtin.set_fact"]["slm_api_old_slm"]
    env = jinja2.Environment(autoescape=False)  # noqa: S701 - a condition, not markup
    old = env.from_string(decide).render(_slm_api_probe=probe, _slm_api_health=health).strip()
    return eval_when(when_of(named(tasks, "Log in with the admin password")), slm_api_old_slm=old)


def test_the_password_login_follows_only_an_old_slms_answer() -> None:
    slm = {"json": {"nodes_online": 0, "nodes_total": 1}}
    assert _login_runs({"status": 404}, slm)
    for other in ({"status": 200}, {"status": 401}, {"status": 403}, {"status": 503}, {"status": -1}, {}):
        assert not _login_runs(other, slm), other
    for stranger in ({}, {"skipped": True}, {"json": {"status": "healthy"}}):
        assert not _login_runs({"status": 404}, stranger), stranger


def test_the_token_check_is_asked_even_when_no_token_was_made() -> None:
    probe = named(load_tasks(_ANSIBLE / "_shared" / "tasks" / "slm_api_auth.yml"), "Ask whether the SLM accepts")
    assert "when" not in probe
