# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""GET /recordings/{id}/progress SSE stream (#20910).

Pins ownership (same 404 as get_recording), the event shape useSseProgress.ts
parses, termination on complete/error, an abandoned run or a client that left, and no
limit on time (#23731). Status changes are driven from the fake sleep, so there are no real sleeps.
"""

import json
import time
from types import SimpleNamespace

import pytest
import pytest_asyncio
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from transcriber import run_progress
from transcriber.database import Database
from transcriber.deps import authenticate, get_transcriber_db_from_request
from transcriber.models import RecordingStatus
from transcriber.routes import recordings as rec_routes

USER_HEADER = "x-test-user"


@pytest.fixture(autouse=True)
def entries(monkeypatch):
    """The progress entries the runs would keep in Redis, by key."""
    held = {}

    class _Redis:
        async def get(self, key):
            return held.get(key)

    async def client(**_kwargs):
        return _Redis()

    monkeypatch.setattr(run_progress, "get_async_redis_client", client)
    return held


@pytest_asyncio.fixture
async def db(tmp_path):
    _db = Database(str(tmp_path / "t.db"))
    await _db.connect()
    try:
        yield _db
    finally:
        await _db.close()


@pytest_asyncio.fixture
async def client(db):
    app = FastAPI()

    @app.middleware("http")
    async def set_user(request: Request, call_next):
        uid = request.headers.get(USER_HEADER)
        if uid:
            request.state.user = SimpleNamespace(id=uid)
        return await call_next(request)

    app.dependency_overrides[get_transcriber_db_from_request] = lambda: db
    app.dependency_overrides[authenticate] = lambda: None
    app.include_router(rec_routes.router, prefix="/api/transcriber")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest_asyncio.fixture
async def rec_id(db, tmp_path):
    pid = await db.create_project("p", "", "alice")
    return await db.create_recording(pid, "a.wav", str(tmp_path / "a.wav"), "alice")


def _script_sleep(monkeypatch, db, rid, statuses):
    """Replace the route's pause: each tick advances the recording to the next status."""
    steps = list(statuses)
    ticks = []

    async def fake_sleep(_delay):
        ticks.append(1)
        if steps:
            status = steps.pop(0)
            await db.update_recording_status(rid, status)
            if status == RecordingStatus.PROCESSING.value:
                await _beat(db, rid, time.time())  # a claimed run always has a heartbeat

    monkeypatch.setattr(rec_routes, "_sleep", fake_sleep)
    return ticks


async def _beat(db, rid, at):
    await db._db().execute("UPDATE recordings SET heartbeat_at=? WHERE id=?", (at, rid))
    await db._db().commit()


def _events(body: str) -> list[dict]:
    return [json.loads(c[len("data: ") :]) for c in body.split("\n\n") if c.startswith("data: ")]


async def _stream(client, rid, user="alice"):
    return await client.get(f"/api/transcriber/recordings/{rid}/progress", headers={USER_HEADER: user})


@pytest.mark.asyncio
async def test_owner_streams_until_complete(client, db, rec_id, monkeypatch):
    _script_sleep(monkeypatch, db, rec_id, [RecordingStatus.PROCESSING.value, RecordingStatus.COMPLETE.value])
    r = await _stream(client, rec_id)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert _events(r.text) == [
        {"step": "pending"},
        {"step": "processing"},
        {"percent": 100, "step": "complete"},
    ]


@pytest.mark.asyncio
async def test_stream_ends_with_error_event(client, db, rec_id, monkeypatch):
    _script_sleep(monkeypatch, db, rec_id, [RecordingStatus.ERROR.value])
    events = _events((await _stream(client, rec_id)).text)
    assert events[-1] == {"error": True, "step": "error"}
    assert all("percent" not in e for e in events[1:])


@pytest.mark.asyncio
async def test_unchanged_status_emits_once(client, db, rec_id, monkeypatch):
    seq = [RecordingStatus.PENDING.value, RecordingStatus.PENDING.value, RecordingStatus.COMPLETE.value]
    ticks = _script_sleep(monkeypatch, db, rec_id, seq)
    events = _events((await _stream(client, rec_id)).text)
    assert [e["step"] for e in events] == ["pending", "complete"]
    assert len(ticks) == 3


@pytest.mark.asyncio
async def test_non_owner_and_unknown_id_get_404(client, rec_id):
    assert (await _stream(client, rec_id, user="bob")).status_code == 404
    assert (await _stream(client, rec_id + 999)).status_code == 404


@pytest.mark.asyncio
async def test_the_stream_outlives_the_old_maximum(client, db, rec_id, monkeypatch):
    """4000 one-second polls are past the former 3600 s bound: no error, and the run is followed to its end."""
    monkeypatch.setattr(rec_routes, "_PROGRESS_POLL_S", 1.0)
    ticks = []

    async def fake_sleep(_delay):
        ticks.append(1)
        if len(ticks) == 4001:
            await db.update_recording_status(rec_id, RecordingStatus.COMPLETE.value)

    monkeypatch.setattr(rec_routes, "_sleep", fake_sleep)
    events = _events((await _stream(client, rec_id)).text)
    assert len(ticks) == 4001
    assert events == [{"step": "pending"}, {"percent": 100, "step": "complete"}]


@pytest.mark.asyncio
async def test_an_abandoned_run_ends_the_stream(client, db, rec_id):
    await db.update_recording_status(rec_id, RecordingStatus.PROCESSING.value)
    await _beat(db, rec_id, time.time() - 86400)
    events = _events((await _stream(client, rec_id)).text)
    assert events == [{"step": "processing"}, {"error": True, "step": "abandoned"}]


@pytest.mark.asyncio
async def test_a_client_that_leaves_ends_the_stream_without_an_error(db, rec_id, monkeypatch):
    ticks = _script_sleep(monkeypatch, db, rec_id, [])

    class _Leaves:
        async def is_disconnected(self):
            return len(ticks) >= 3

    body = "".join([chunk async for chunk in rec_routes._progress_stream(rec_id, db, _Leaves())])
    assert _events(body) == [{"step": "pending"}]
    assert body.count(": keepalive") == 2


@pytest.mark.asyncio
async def test_recording_deleted_mid_stream_reports_missing(client, db, rec_id, monkeypatch):
    async def fake_sleep(_delay):
        await db._db().execute("DELETE FROM recordings WHERE id=?", (rec_id,))
        await db._db().commit()

    monkeypatch.setattr(rec_routes, "_sleep", fake_sleep)
    events = _events((await _stream(client, rec_id)).text)
    assert events[-1] == {"error": True, "step": "missing"}


async def _claimed_then_complete(db, rid, monkeypatch, entries, ticks):
    """A claimed run whose entries change on each poll, as its worker would write them, then completes."""
    run_id = await db.claim_run(rid, time.time())
    script = list(ticks)

    async def fake_sleep(_delay):
        if not script:
            await db.update_recording_status(rid, RecordingStatus.COMPLETE.value)
            return
        of_run, value = script.pop(0)
        entries[run_progress._key(rid, run_id + of_run)] = value

    monkeypatch.setattr(rec_routes, "_sleep", fake_sleep)


@pytest.mark.asyncio
async def test_a_run_under_way_streams_its_stage_and_share(client, db, rec_id, monkeypatch, entries):
    ticks = [
        (0, '{"stage": "separating"}'),
        (0, '{"stage": "transcribing", "percent": 40}'),
        (0, '{"stage": "transcribing", "percent": 40}'),
    ]
    await _claimed_then_complete(db, rec_id, monkeypatch, entries, ticks)
    body = (await _stream(client, rec_id)).text
    assert _events(body) == [
        {"step": "processing"},
        {"step": "processing", "stage": "separating"},
        {"step": "processing", "stage": "transcribing", "percent": 40},
        {"percent": 100, "step": "complete"},
    ]
    assert body.count(": keepalive") == 1


@pytest.mark.asyncio
async def test_the_entry_of_an_earlier_run_is_not_shown(client, db, rec_id, monkeypatch, entries):
    ticks = [(-1, '{"stage": "transcribing", "percent": 90}')]
    await _claimed_then_complete(db, rec_id, monkeypatch, entries, ticks)
    assert _events((await _stream(client, rec_id)).text) == [
        {"step": "processing"},
        {"percent": 100, "step": "complete"},
    ]


@pytest.mark.asyncio
async def test_the_stream_works_without_a_number_when_redis_cannot_be_reached(client, db, rec_id, monkeypatch):
    async def down(**_kwargs):
        raise ConnectionError("down")

    monkeypatch.setattr(run_progress, "get_async_redis_client", down)
    await _claimed_then_complete(db, rec_id, monkeypatch, {}, [])
    assert _events((await _stream(client, rec_id)).text) == [
        {"step": "processing"},
        {"percent": 100, "step": "complete"},
    ]


@pytest.mark.parametrize("raw", ["abc", "0", "-5", "nan"])
def test_poll_interval_env_cannot_become_a_busy_loop(monkeypatch, raw):
    import importlib

    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_PROGRESS_POLL_S", raw)
    try:
        mod = importlib.reload(rec_routes)
        assert mod._PROGRESS_POLL_S == 1.0
    finally:
        monkeypatch.delenv("AUTOBOT_TRANSCRIBER_PROGRESS_POLL_S")
        importlib.reload(rec_routes)
