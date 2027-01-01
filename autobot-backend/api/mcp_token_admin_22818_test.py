# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The token routes store a digest and the minter, and propose the re-key of older tokens (#22818, #22437)."""

import json
import logging
import traceback
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import fakeredis
import fakeredis.aioredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis.asyncio.client import Pipeline
from redis.exceptions import ResponseError

import api.mcp_token_admin as route
from api.user_management.dependencies import get_db_session
from auth_middleware import get_current_user
from models.approval import Approval
from services import mcp_client_tokens as tokens
from services.approval_gate_service import ApprovalGateService
from testkit.canonical_gate import real_admin_gate
from testkit.fake_async_session import FakeAsyncSession

ACCOUNT = "0b7c8e52-2f0a-4a53-9f0e-6b0d5b1f2818"
ADMIN = {"id": ACCOUNT, "username": "renamed", "role": "admin"}
OLD_RAW = "raw-token-value-old"
TOKENS, REKEY = "/api/mcp/tokens", "/api/mcp/token-rekey"


@pytest.fixture
def store(monkeypatch):
    server = fakeredis.FakeServer()

    async def _client():
        return fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)

    monkeypatch.setattr(route, "_get_redis", _client)
    return fakeredis.FakeRedis(server=server, decode_responses=True)


@pytest.fixture
def audited(monkeypatch):
    rows = []

    async def _audit_log(operation, **kwargs):
        rows.append((operation, kwargs))
        return True

    async def _noop():
        return None

    monkeypatch.setattr(ApprovalGateService, "_notify", lambda self, event, approval: _noop())
    monkeypatch.setattr("services.kb_cleanup_proposals.audit_log", _audit_log)
    return rows


def _client(user: dict = ADMIN, session=None) -> TestClient:
    app = FastAPI()
    app.include_router(route.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db_session] = lambda: session or FakeAsyncSession(assign_ids=uuid.uuid4)
    return TestClient(app)


def _plant_old(store, token_id="old-1", raw=OLD_RAW, scope="code") -> None:
    record = {"token_id": token_id, "scopes": [scope], "label": "", "created_at": 1.0, "last_used": None}
    store.set(f"mcp:token:by_secret:{raw}", json.dumps(record))
    store.set(f"mcp:token:id:{token_id}", raw)
    store.sadd("mcp:tokens:index", token_id)


def _dump(store) -> dict:
    return {key: store.smembers(key) if store.type(key) == "set" else store.get(key) for key in store.keys("*")}


def test_a_new_token_is_stored_without_its_secret_and_names_the_account(store):
    made = _client().post(TOKENS, json={"scopes": ["code"], "label": "Editor"})
    assert made.status_code == 201, made.text
    secret = made.json()["token"].split(":", 1)[0]

    assert secret not in repr(_dump(store))
    (record,) = [json.loads(value) for key, value in _dump(store).items() if ":by_digest:" in key]
    assert record["minted_by"] == ACCOUNT
    assert "renamed" not in repr(_dump(store))


NO_ACCOUNT = {"username": "renamed", "sub": "renamed", "role": "admin"}


@pytest.mark.parametrize("scopes", [["code"], ["kb", "code"]], ids=["code", "kb and code"])
def test_a_caller_without_an_account_mints_no_code_token_and_is_told_to_sign_in(store, scopes):
    made = _client(NO_ACCOUNT).post(TOKENS, json={"scopes": scopes})
    assert made.status_code == 403
    assert "Sign in to AutoBot to mint a token" in made.text
    assert _dump(store) == {}


def test_a_caller_without_an_account_mints_a_token_without_the_code_scope(store):
    made = _client(NO_ACCOUNT).post(TOKENS, json={"scopes": ["kb", "memory", "agents"]})
    assert made.status_code == 201, made.text
    (record,) = [json.loads(value) for key, value in _dump(store).items() if ":by_digest:" in key]
    assert record["minted_by"] is None


def test_an_account_is_recorded_also_without_the_code_scope(store):
    assert _client().post(TOKENS, json={"scopes": ["kb"]}).status_code == 201
    (record,) = [json.loads(value) for key, value in _dump(store).items() if ":by_digest:" in key]
    assert record["minted_by"] == ACCOUNT


def test_the_list_marks_only_a_code_token_that_names_no_minter(store):
    _plant_old(store)
    _plant_old(store, token_id="old-2", raw="raw-token-value-other", scope="kb")
    made = _client().post(TOKENS, json={"scopes": ["code"]}).json()
    listed = _client().get(TOKENS)
    marks = {t["token_id"]: t["mint_again"] for t in listed.json()["tokens"]}
    assert marks == {"old-1": True, "old-2": False, made["token_id"]: False}
    assert OLD_RAW not in listed.text


@pytest.mark.parametrize("sign_in", [True, False], ids=["sign-in on", "sign-in off"])
def test_a_minter_that_is_no_account_id_is_marked_while_sign_in_is_on(store, monkeypatch, sign_in):
    """With sign-in off every caller is the one fixed administrator, whose id names no account."""
    fixed = {"user_id": "admin", "sub": "admin", "username": "admin", "role": "admin", "auth_disabled": True}
    assert _client(fixed).post(TOKENS, json={"scopes": ["code"]}).status_code == 201

    monkeypatch.setattr("auth_middleware.get_auth_middleware", lambda: SimpleNamespace(enable_auth=sign_in))

    (listed,) = _client().get(TOKENS).json()["tokens"]
    assert listed["mint_again"] is sign_in


def test_a_non_admin_is_refused_on_the_rekey_routes(store):
    auth = MagicMock()
    auth.get_user_from_request.return_value = {"username": "u2", "role": "user", "user_id": "u2"}
    with real_admin_gate(auth) as wire:
        client = wire(_client())
        assert client.get(REKEY).status_code in (401, 403)
        assert client.post(f"{REKEY}/requests").status_code in (401, 403)


def test_there_is_nothing_to_propose_without_an_older_token(store, audited):
    _client().post(TOKENS, json={"scopes": ["kb"]})
    session = FakeAsyncSession(assign_ids=uuid.uuid4)
    assert _client().get(REKEY).json()["count"] == 0
    assert _client(session=session).post(f"{REKEY}/requests").status_code == 409
    assert audited == [] and not session.added


def test_the_proposal_is_one_pending_request_that_changes_nothing_and_names_no_secret(store, audited):
    _plant_old(store)
    before = _dump(store)
    session = FakeAsyncSession(assign_ids=uuid.uuid4)
    assert _client().get(REKEY).json()["count"] == 1

    made = _client(session=session).post(f"{REKEY}/requests")

    assert made.status_code == 201, made.text
    (approval,) = [o for o in session.added if isinstance(o, Approval)]
    assert approval.status == "pending" and approval.approval_type == "destructive_action"
    assert approval.context == {"action": "mcp_tokens_rekey", "scope": "all"}
    assert [operation for operation, _ in audited] == ["mcp.tokens_rekey_proposed"]
    assert OLD_RAW not in approval.title + approval.description + made.text + repr(audited)
    assert _dump(store) == before


@pytest.fixture
def refused_writes(monkeypatch):
    """Redis refuses every transaction; the error quotes the command that names the older record, as redis-py does."""
    refused = []

    async def _refuse(self, raise_on_error=True):
        commands = [args for args, _options in self.command_stack]
        refused.append(commands)
        number, naming = next((n, c) for n, c in enumerate(commands, start=1) if OLD_RAW in " ".join(map(str, c)))
        error = ResponseError("MISCONF writes are refused")
        self.annotate_exception(error, number, naming)
        assert OLD_RAW in str(error), "the stand-in must quote the command"
        raise error

    monkeypatch.setattr(Pipeline, "execute", _refuse)
    return refused


@pytest.mark.asyncio
@pytest.mark.parametrize("step", [tokens.remove_token, tokens.rekey_token], ids=["remove", "rekey"])
async def test_a_refused_write_raises_without_the_secret(store, refused_writes, step):
    _plant_old(store)
    before = _dump(store)

    with pytest.raises(ResponseError) as raised:
        await step(await route._get_redis(), "old-1")

    assert OLD_RAW not in "".join(traceback.format_exception(raised.value))
    assert refused_writes and _dump(store) == before


@pytest.mark.asyncio
async def test_a_revoke_names_the_record_keys_last(store, refused_writes):
    """Redis reports a refused transaction for its first command."""
    _plant_old(store)
    with pytest.raises(ResponseError):
        await tokens.remove_token(await route._get_redis(), "old-1")
    [commands] = refused_writes
    assert [tuple(command[:2]) for command in commands] == [
        ("SREM", "mcp:tokens:index"),
        ("DEL", "mcp:token:id:old-1"),
        ("DEL", f"mcp:token:by_secret:{OLD_RAW}"),
    ]


def test_a_refused_revoke_puts_no_secret_into_the_answer_or_the_log(store, refused_writes, caplog):
    _plant_old(store)
    with caplog.at_level(logging.DEBUG):
        answer = _client().delete(f"{TOKENS}/old-1")
    assert answer.status_code >= 500 and refused_writes
    assert "ResponseError" in caplog.text
    assert OLD_RAW not in answer.text + caplog.text
