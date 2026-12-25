# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A media element plays with a short-lived cookie ticket and nothing else (#23668)."""

import asyncio
from types import SimpleNamespace

import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException, Request
from httpx import ASGITransport, AsyncClient

from transcriber import media_ticket
from transcriber.database import Database
from transcriber.deps import authenticate, get_transcriber_db_from_request
from transcriber.routes import media
from transcriber.routes.media import router, ticket_cookie


@pytest_asyncio.fixture
async def ctx(tmp_path, monkeypatch):
    monkeypatch.setattr(media_ticket, "_key", lambda: b"test-key")

    async def no_login(_request):
        raise HTTPException(401, "Authentication required")

    monkeypatch.setattr(media, "get_current_user", no_login)
    db = Database(str(tmp_path / "t.db"))
    await db.connect()
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    audio = uploads / "a.wav"
    await asyncio.to_thread(audio.write_bytes, bytes(1000))
    pid = await db.create_project("P", "", "u1")
    rid = await db.create_recording(pid, "a.wav", str(audio), "u1")
    second = await db.create_recording(pid, "b.wav", str(audio), "u1")
    who = SimpleNamespace(id="u1", is_admin=False)
    app = FastAPI()
    app.state.transcriber_upload_dir = str(uploads)

    def as_caller(request: Request) -> None:
        request.state.user = who

    async def the_db():
        return db

    app.dependency_overrides[authenticate] = as_caller
    app.dependency_overrides[get_transcriber_db_from_request] = the_db
    app.include_router(router, prefix="/api/transcriber")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield SimpleNamespace(client=client, rid=rid, second=second, who=who)
    await db.close()


def _url(recording_id, tail="audio/chunks"):
    return f"/api/transcriber/recordings/{recording_id}/{tail}"


@pytest.mark.asyncio
async def test_a_ticket_cookie_plays_ranges_and_is_scoped_to_one_recording(ctx):
    granted = await ctx.client.post(_url(ctx.rid, "media-ticket"))
    cookie = granted.headers["set-cookie"].lower()
    assert "path=/api/transcriber;" in cookie and "httponly" in cookie and "samesite=strict" in cookie
    played = await ctx.client.get(_url(ctx.rid), headers={"Range": "bytes=0-99"})
    assert played.status_code == 206 and played.headers["content-range"] == "bytes 0-99/1000"
    ticket = granted.cookies[ticket_cookie(ctx.rid)]
    other = await ctx.client.get(_url(ctx.second), headers={"Cookie": f"{ticket_cookie(ctx.second)}={ticket}"})
    assert other.status_code == 401


@pytest.mark.asyncio
async def test_no_ticket_an_expired_one_and_another_user_are_refused(ctx, monkeypatch):
    assert (await ctx.client.get(_url(ctx.rid))).status_code == 401
    monkeypatch.setattr(media_ticket, "lifetime_seconds", lambda: -1)
    expired = media_ticket.issue("u1", ctx.rid, is_admin=False)
    assert media_ticket.read(expired, ctx.rid) is None
    ctx.who.id = "u2"
    assert (await ctx.client.post(_url(ctx.rid, "media-ticket"))).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("signature", ["0" * 64, "\u0101" * 64, ""])
async def test_a_forged_signature_is_no_ticket_and_no_error(ctx, signature):
    payload = media_ticket.issue("u1", ctx.rid, is_admin=False).split(".")[0]
    assert media_ticket.read(f"{payload}.{signature}", ctx.rid) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("user_id", "status"), [("u1", 200), ("u2", 404)])
async def test_a_login_reaches_the_file_without_a_ticket_under_the_same_ownership_rule(
    ctx, monkeypatch, user_id, status
):
    async def signed_in(_request):
        return {"user_id": user_id, "role": "user"}

    monkeypatch.setattr(media, "get_current_user", signed_in)
    assert (await ctx.client.get(_url(ctx.rid))).status_code == status


@pytest.mark.asyncio
async def test_the_ownership_rule_is_applied_again_when_playing(ctx):
    forged_for_stranger = media_ticket.issue("u2", ctx.rid, is_admin=False)
    response = await ctx.client.get(
        _url(ctx.rid), headers={"Cookie": f"{ticket_cookie(ctx.rid)}={forged_for_stranger}"}
    )
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_signing_out_expires_every_ticket_the_browser_holds(ctx):
    await ctx.client.post(_url(ctx.rid, "media-ticket"))
    await ctx.client.post(_url(ctx.second, "media-ticket"))

    dropped = await ctx.client.delete("/api/transcriber/media-tickets")

    assert dropped.status_code == 204
    expired = dropped.headers.get_list("set-cookie")
    assert sorted(c.split("=")[0] for c in expired) == sorted(map(ticket_cookie, (ctx.rid, ctx.second)))
    assert all("max-age=0" in c.lower() and "path=/api/transcriber;" in c.lower() for c in expired)
    assert (await ctx.client.get(_url(ctx.rid))).status_code == 401
