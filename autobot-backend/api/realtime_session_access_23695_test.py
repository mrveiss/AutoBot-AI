# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who may list and write realtime voice sessions (#23695), and who a tool call is audited as (#17736).

Real routes over the real telemetry service and an in-memory Redis; only the login is overridden.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.realtime_session import router
from api.user_management.dependencies import get_current_user
from services.voice_realtime_access import may_write_session
from services.voice_realtime_usage import EndedSession, UsageDelta
from tests.helpers._voice_realtime_fakes import (
    FakeRedis,
    bare_telemetry,
    calls_over_fake_redis,
    make_record,
    realtime_price,
)

_BASE = "/api/voice/realtime"
_ALICE = {"user_id": "alice", "role": "user", "org_id": "org"}
_ADMIN = {"user_id": "root", "role": "admin", "org_id": "org"}
_OLD = "2020-01-01T00:00:00+00:00"


class _ScanRedis(FakeRedis):
    """FakeRedis plus the two reads the listing uses; keys scan in insertion order."""

    async def scan_iter(self, match="*", count=None):
        for key in list(self.stored):
            yield key

    async def mget(self, keys):
        return [self.stored.get(k) for k in keys]


def _store(redis: _ScanRedis, session_id: str, user_id: str | None, **fields) -> None:
    record = make_record(session_id=session_id, user_id=user_id, **fields)
    redis.stored[f"voice_realtime_session:{session_id}"] = json.dumps(record.to_dict())


def _load(redis: _ScanRedis, session_id: str) -> dict:
    return json.loads(redis.stored[f"voice_realtime_session:{session_id}"])


@pytest.fixture
def redis(monkeypatch):
    fake = _ScanRedis()
    telemetry = bare_telemetry(fake)
    monkeypatch.setattr("services.voice_realtime_telemetry.get_telemetry_settings", lambda: {"enabled": True})
    monkeypatch.setattr("services.voice_realtime_telemetry.get_voice_realtime_telemetry", lambda: telemetry)
    calls_over_fake_redis(monkeypatch)
    return fake


def _client(user: dict) -> TestClient:
    app = FastAPI()
    app.include_router(router, prefix=_BASE)
    app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app)


def _listed(user: dict, query: str = "") -> set[str]:
    response = _client(user).get(f"{_BASE}/sessions{query}")
    assert response.status_code == 200
    return {row["session_id"] for row in response.json()}


class TestListing:
    @pytest.fixture(autouse=True)
    def _two_users_and_an_admin(self, redis):
        _store(redis, "a1", "alice")
        _store(redis, "b1", "bob")
        _store(redis, "r1", "root")
        _store(redis, "legacy", None)

    @pytest.mark.parametrize("query", ["", "?user_id=alice", "?user_id=bob"])
    def test_a_user_gets_only_their_own_whatever_they_ask_for(self, query):
        assert _listed(_ALICE, query) == {"a1"}

    def test_an_administrator_lists_all_including_ownerless(self):
        assert _listed(_ADMIN) == {"a1", "b1", "r1", "legacy"}

    @pytest.mark.parametrize("asked,expected", [("root", "r1"), ("bob", "b1")])
    def test_an_administrator_lists_one_users(self, asked, expected):
        assert _listed(_ADMIN, f"?user_id={asked}") == {expected}

    def test_a_caller_with_no_identity_gets_nothing(self):
        assert _listed({"role": "user"}) == set()

    @pytest.mark.parametrize("limit", [0, -1, 101])
    def test_the_limit_is_bounded(self, limit):
        assert _client(_ALICE).get(f"{_BASE}/sessions?limit={limit}").status_code == 422


def test_the_newest_of_the_caller_are_returned_from_beyond_the_first_keys(redis, monkeypatch):
    monkeypatch.setattr("services.voice_realtime_access.REDIS_SCAN_COUNT", 4)
    for i in range(20):
        _store(redis, f"b{i}", "bob", started_at="2026-01-09T00:00:00+00:00")
    for session_id, day in (("oldest", "01"), ("newest", "03"), ("middle", "02")):
        _store(redis, session_id, "alice", started_at=f"2026-01-{day}T00:00:00+00:00")

    response = _client(_ALICE).get(f"{_BASE}/sessions?limit=2")

    assert [row["session_id"] for row in response.json()] == ["newest", "middle"]


def test_a_session_start_records_the_caller_as_owner(redis):
    negotiation = MagicMock(answer=b"answer", media_type="application/sdp", headers={}, call_id="rtc_1")
    provider = MagicMock(provider_id="openai", negotiate=AsyncMock(return_value=negotiation))
    listing = patch("api.realtime_session._session_tools", AsyncMock(return_value=[]))
    priced = patch("api.realtime_session.complete_price", AsyncMock(return_value=realtime_price()))
    with patch("api.realtime_session.get_active_realtime_provider", return_value=provider), listing, priced:
        response = _client(_ALICE).post(f"{_BASE}/session", data={"sdp": "v=0", "provider": "openai"})

    stored = _load(redis, response.headers["x-realtime-session-id"])
    assert stored["user_id"] == "alice" and stored["price"] == realtime_price().to_dict()


def _write(user: dict, session_id: str, path: str):
    body = {"input_tokens": 7} if path == "response_done" else {"reason": "normal"}
    return _client(user).post(f"{_BASE}/session/{session_id}/{path}", json=body)


def _untouched(redis, session_id: str, before: str) -> bool:
    return redis.stored[f"voice_realtime_session:{session_id}"] == before


@pytest.mark.parametrize("path", ["end", "response_done"])
class TestWriteOwnership:
    def test_another_users_session_is_untouched_and_answers_like_an_unknown_one(self, redis, path, caplog):
        _store(redis, "b1", "bob")
        before = redis.stored["voice_realtime_session:b1"]

        foreign = _write(_ALICE, "b1", path)
        unknown = _write(_ALICE, "nope", path)

        assert _untouched(redis, "b1", before)
        assert "session_id=b1" in caplog.text
        assert foreign.status_code == unknown.status_code == 200
        assert foreign.json() == {k: ("b1" if v == "nope" else v) for k, v in unknown.json().items()}

    def test_the_owner_writes(self, redis, path):
        _store(redis, "a1", "alice")
        before = redis.stored["voice_realtime_session:a1"]
        assert _write(_ALICE, "a1", path).status_code == 200
        assert not _untouched(redis, "a1", before)

    def test_a_running_session_with_no_owner_is_written_and_not_claimed(self, redis, path):
        _store(redis, "up", None)
        before = redis.stored["voice_realtime_session:up"]
        _write(_ALICE, "up", path)
        assert not _untouched(redis, "up", before)
        assert _load(redis, "up")["user_id"] is None

    @pytest.mark.parametrize("fields", [{"started_at": _OLD}, {"ended_at": _OLD}])
    def test_an_old_or_ended_record_with_no_owner_is_read_only(self, redis, path, fields):
        _store(redis, "old", None, **fields)
        before = redis.stored["voice_realtime_session:old"]
        _write(_ALICE, "old", path)
        assert _untouched(redis, "old", before)


class _FirstReadFails(_ScanRedis):
    """A Redis whose first GET raises and every later one works: the transient failure."""

    failed = False

    async def get(self, key):
        if not self.failed:
            self.failed = True
            raise ConnectionError("redis blip")
        return await super().get(key)


def test_a_failed_owner_lookup_refuses_without_failing_the_request(monkeypatch):
    """The real service: a swallowed read error would count as "no record" and let the write through."""
    fake = _FirstReadFails()
    telemetry = bare_telemetry(fake)
    monkeypatch.setattr("services.voice_realtime_telemetry.get_telemetry_settings", lambda: {"enabled": True})
    monkeypatch.setattr("services.voice_realtime_telemetry.get_voice_realtime_telemetry", lambda: telemetry)
    _store(fake, "b1", "bob")
    before = fake.stored["voice_realtime_session:b1"]

    response = _write(_ALICE, "b1", "end")

    assert response.status_code == 200 and fake.failed
    assert _untouched(fake, "b1", before)


class _ReadsFail(_ScanRedis):
    async def get(self, key):
        raise ConnectionError("redis down")


def _service(monkeypatch, redis, *, enabled: bool = True):
    """The real service over *redis*, holding alice's running session in this worker's memory."""
    telemetry = bare_telemetry(redis)
    telemetry._in_memory_sessions["a1"] = make_record(session_id="a1", user_id="alice")
    monkeypatch.setattr("services.voice_realtime_telemetry.get_telemetry_settings", lambda: {"enabled": enabled})
    monkeypatch.setattr("services.voice_realtime_telemetry.get_voice_realtime_telemetry", lambda: telemetry)
    return telemetry


async def _assert_the_local_owner_decides():
    assert await may_write_session("a1", "alice")
    assert not await may_write_session("a1", "bob")  # the local record was used, not treated as "no record"


def test_the_owners_write_lands_after_a_failed_read_when_this_worker_holds_the_session(monkeypatch):
    fake = _FirstReadFails()
    telemetry = _service(monkeypatch, fake)
    _store(fake, "a1", "alice", started_at=telemetry._in_memory_sessions["a1"].started_at)

    assert _write(_ALICE, "a1", "end").status_code == 200

    assert fake.failed and _load(fake, "a1")["ended_at"]


@pytest.mark.asyncio
async def test_a_failing_read_falls_back_to_the_local_record(monkeypatch):
    _service(monkeypatch, _ReadsFail())
    await _assert_the_local_owner_decides()


@pytest.mark.asyncio
async def test_with_telemetry_off_redis_is_not_read(monkeypatch):
    _service(monkeypatch, _ReadsFail(), enabled=False)
    await _assert_the_local_owner_decides()
    assert await may_write_session("elsewhere", "alice")


@pytest.mark.asyncio
async def test_without_a_redis_client_the_local_record_decides_and_any_other_session_is_refused(monkeypatch):
    telemetry = _service(monkeypatch, None)
    telemetry._get_redis = AsyncMock(return_value=None)
    await _assert_the_local_owner_decides()
    assert not await may_write_session("elsewhere", "alice")


@pytest.mark.asyncio
@pytest.mark.parametrize("redis", [_ScanRedis(), None], ids=["redis is back", "no client"])
async def test_a_session_whose_end_is_still_queued_keeps_its_owner(monkeypatch, redis):
    telemetry = _service(monkeypatch, redis)
    telemetry._get_redis = AsyncMock(return_value=redis)
    base = telemetry._in_memory_sessions.pop("a1")
    ended = make_record(session_id="a1", user_id="alice", ended_at=base.started_at)
    telemetry._ended_unflushed["a1"] = EndedSession(base, UsageDelta(), ended)
    await _assert_the_local_owner_decides()


def test_one_unreadable_start_time_does_not_break_the_listing(redis):
    _store(redis, "good", "alice")
    _store(redis, "bad", "alice", started_at="not a time")
    assert _listed(_ALICE) == {"good"}


def _bridge():
    """The real bridge, so the audit entry is the one production writes; transport and discovery are stubbed."""
    from services.realtime_mcp_bridge import RealtimeMCPBridge, RealtimeTool, _ToolEntry

    bridge = RealtimeMCPBridge(server_uris=[])
    bridge._registry["crm"] = _ToolEntry(server_id="autobot", server_uri=None, original_name="crm")
    bridge.list_realtime_tools = AsyncMock(return_value=[RealtimeTool(name="crm", description="")])
    bridge._call_via_transport = AsyncMock(return_value="ok")
    return bridge


def _call_tool(session_id: str | None, headers: dict | None = None) -> AsyncMock:
    """POST one permitted tool call as alice; returns the audit sink."""
    from services.ai_line_enforcement import Outcome

    audit = AsyncMock()
    verdict = MagicMock(outcome=Outcome.RUN)
    with (
        patch("services.realtime_mcp_bridge.get_realtime_bridge", AsyncMock(return_value=_bridge())),
        patch("services.realtime_mcp_bridge.enforce_line", AsyncMock(return_value=verdict)),
        patch("services.realtime_mcp_bridge._audit_log", audit),
    ):
        response = _client(_ALICE).post(
            f"{_BASE}/tools/call",
            json={"call_id": "c1", "name": "crm", "arguments": {}, "session_id": session_id},
            headers=headers or {},
        )
    assert response.status_code == 200 and response.json()["is_error"] is False
    return audit


def test_the_tool_audit_record_names_the_caller(redis):
    audit = _call_tool("unknown-session")
    assert audit.await_args.kwargs["user_id"] == "alice"


def test_the_login_session_header_never_reaches_the_audit_record(redis):
    audit = _call_tool(None, {"X-Session-ID": "login-token"})
    assert audit.await_args.kwargs["session_id"] is None
    assert "login-token" not in repr(audit.await_args_list)


@pytest.mark.parametrize("owner,attributed,calls", [("alice", "s1", 1), ("bob", None, 0)])
def test_a_tool_call_counts_only_on_the_callers_own_session(redis, owner, attributed, calls):
    _store(redis, "s1", owner)
    audit = _call_tool("s1")
    assert audit.await_args.kwargs["session_id"] == attributed
    assert _load(redis, "s1")["tool_calls"] == calls
