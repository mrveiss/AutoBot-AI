# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Video is streamed in bounded ranges, behind the audio route's checks (#23668)."""

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from autobot_shared.ssot_constants import SecurityConstants
from transcriber.database import Database
from transcriber.deps import get_transcriber_db_from_request
from transcriber.media_ticket import TicketHolder
from transcriber.routes.media import playback_caller, router
from transcriber.routes.recordings import _parse_range

_UPLOAD_MODAL = (
    Path(__file__).resolve().parents[3] / "autobot-frontend" / "src" / "components" / "transcriber" / "UploadModal.vue"
)


@pytest_asyncio.fixture
async def ctx(tmp_path):
    db = Database(str(tmp_path / "t.db"))
    await db.connect()
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    video = uploads / "clip.mp4"
    await asyncio.to_thread(video.write_bytes, bytes(200_000))
    pid = await db.create_project("P", "", "u1")
    rid = await db.create_recording(pid, "clip.mp4", str(video), "u1")
    outside = tmp_path / "outside.mp4"
    await asyncio.to_thread(outside.write_bytes, b"x")
    escaped = await db.create_recording(pid, "outside.mp4", str(outside), "u1")
    who = SimpleNamespace(id="u1", is_admin=False)
    app = FastAPI()
    app.state.transcriber_upload_dir = str(uploads)

    def as_caller() -> TicketHolder:
        return TicketHolder(who.id, who.is_admin)

    async def the_db():
        return db

    app.dependency_overrides[playback_caller] = as_caller
    app.dependency_overrides[get_transcriber_db_from_request] = the_db
    app.include_router(router, prefix="/api/transcriber")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield SimpleNamespace(client=client, rid=rid, escaped=escaped, who=who)
    await db.close()


def _get(ctx, recording_id, byte_range="bytes=0-"):
    url = f"/api/transcriber/recordings/{recording_id}/audio/chunks"
    return ctx.client.get(url, headers={"Range": byte_range})


@pytest.mark.asyncio
async def test_video_is_served_in_ranges_of_bounded_size(ctx, monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_MEDIA_RANGE_MAX_BYTES", "65536")
    response = await _get(ctx, ctx.rid)
    assert response.status_code == 206
    assert response.headers["content-type"] == "video/mp4"
    assert response.headers["content-range"] == "bytes 0-65535/200000"


@pytest.mark.parametrize(
    "header,expected",
    [
        ("bytes=0-", (0, 99)),
        (" bytes = 10 - 19 ", (10, 19)),
        ("bytes=-5", (95, 99)),
        ("bytes=90-500", (90, 99)),
        ("bytes=-", None),
        ("bytes=9-3", None),
        ("bytes=1-2-3", None),
        ("bytes=0-4,6-9", None),
        ("bytes=+1-4", None),
        ("items=0-4", None),
        ("bytes", None),
        ("bytes=" + "9" * 5000 + "-", None),
        ("bytes=" + " " * 200_000 + "x", None),  # a pattern that backtracks over the spaces never gets here
    ],
)
def test_one_range_is_read_and_a_malformed_header_is_ignored(header, expected):
    assert _parse_range(header, 100) == expected


@pytest.mark.asyncio
async def test_video_has_the_audio_route_ownership_and_path_checks(ctx):
    assert (await _get(ctx, ctx.escaped)).status_code == 404
    ctx.who.id = "u2"
    assert (await _get(ctx, ctx.rid)).status_code == 404


def test_every_format_the_upload_page_offers_is_accepted():
    offered = re.search(r"const ACCEPT = '([^']+)'", _UPLOAD_MODAL.read_text(encoding="utf-8")).group(1)
    assert set(offered.split(",")) <= SecurityConstants.ALLOWED_AUDIO_EXTENSIONS


@pytest.mark.asyncio
async def test_a_suffix_range_is_the_end_of_the_file_and_an_end_past_it_is_clamped(ctx):
    suffix = await _get(ctx, ctx.rid, "bytes=-100")
    assert suffix.status_code == 206 and suffix.headers["content-range"] == "bytes 199900-199999/200000"
    clamped = await _get(ctx, ctx.rid, "bytes=199000-999999")
    assert clamped.status_code == 206 and clamped.headers["content-range"] == "bytes 199000-199999/200000"


@pytest.mark.asyncio
async def test_416_only_for_a_range_that_cannot_be_satisfied(ctx):
    for unsatisfiable in ("bytes=200000-", "bytes=-0"):
        assert (await _get(ctx, ctx.rid, unsatisfiable)).status_code == 416
    ignored = await _get(ctx, ctx.rid, "bytes=9-3")
    assert ignored.status_code == 200 and ignored.headers["content-length"] == "200000"
