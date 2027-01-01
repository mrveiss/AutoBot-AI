# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A research source is accepted into the knowledge base by its address, through ``POST /url`` (#12419, #18745)."""

from __future__ import annotations

import sys
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from fastapi import HTTPException

from api import knowledge as mod
from api import knowledge_url_page
from api.schemas_knowledge import AddUrlRequest
from auth_middleware import check_admin_permission
from autobot_shared.api_routing.router_routes import effective_routes
from autobot_shared.testkit.http_responses import streamed_content
from knowledge.upload_rejections import UploadRejection
from testkit.fake_resolver import fake_getaddrinfo
from tests.conftest import load_real_auth_middleware
from tests.helpers._storing_kb import StoringFakeKB

URL = "https://example.com/article"
PAGE = b"<html><head><title>Relay</title></head><body><p>The relay restarts at three.</p></body></html>"
ADMIN = {"user_id": "alice", "role": "admin"}


async def _as_it_is(content, _url, _title=""):
    return content


def _response(status: int, body: bytes = b"", content_type: str = "text/html", location: str = ""):
    headers = {"Content-Type": content_type, **({"Location": location} if location else {})}
    return SimpleNamespace(status=status, headers=headers, content=streamed_content(body), release=AsyncMock())


def _redirect(location: str):
    return _response(302, location=location)


def _web(answers: dict, asked: list):
    """A client session whose requests are answered by address; an exception answer is raised."""

    class _Session:
        def __init__(self, *_args, **kwargs):
            self._connector = kwargs.get("connector")

        async def request(self, _method, url, **_kwargs):
            asked.append(url)
            if isinstance(answers[url], Exception):
                raise answers[url]
            return answers[url]

        async def close(self):
            if self._connector is not None:
                await self._connector.close()

    return _Session


@contextmanager
def _world(answer, **more):
    """The route over a fake knowledge base and web; the SSRF guard is the real one.

    The signed-in person and the audit record are stand-ins, and the route's admin check does not run here.

    *answer* is what the accepted address says; *more* holds further addresses by full URL.
    """
    middleware = MagicMock()
    middleware.get_user_from_request.return_value = ADMIN
    asked: list = []
    session = _web({URL: answer, **more}, asked)
    with StoringFakeKB().rows_patched() as kb:
        kb.asked = asked
        kb.add_document = lambda content, metadata: kb.store_fact(content, dict(metadata))
        with (
            patch.object(mod, "get_or_create_knowledge_base", AsyncMock(return_value=kb)),
            patch.object(mod, "get_auth_middleware", return_value=middleware),
            patch.object(mod, "audit_record", MagicMock()),
            patch("aiohttp.ClientSession", session),
            # The privacy switch refuses every address, which would pass the refusals for the wrong reason.
            patch("autobot_shared.security.ssrf_guard.external_apis_disabled", lambda: False),
            patch("autobot_shared.url_safety.socket.getaddrinfo", fake_getaddrinfo()),
            patch("web_fetch.ingest.storable_page_text", _as_it_is),
        ):
            yield kb


async def _accept(url: str = URL, title: str = "Relay notes"):
    request = AddUrlRequest(url=url, title=title, tags=["web-research"])
    return await mod.add_url_to_knowledge(admin_check=True, request=request, req=SimpleNamespace(app=None, client=None))


@pytest.mark.asyncio
async def test_the_fetched_page_is_stored_with_its_title_and_address() -> None:
    with _world(_response(200, PAGE)) as kb:
        answer = await _accept()

    row = kb.rows[answer.document_id]
    assert "The relay restarts at three." in row["content"]
    metadata = row["metadata"]
    assert (metadata["title"], metadata["source"], metadata["url"], metadata["type"]) == (
        "Relay notes",
        URL,
        URL,
        "url",
    )
    assert (metadata["owner_id"], answer.status) == ("alice", "success")


@pytest.mark.asyncio
async def test_without_a_title_the_pages_own_title_is_used() -> None:
    with _world(_response(200, PAGE)) as kb:
        answer = await _accept(title="")

    assert (answer.title, kb.rows[answer.document_id]["metadata"]["title"]) == ("Relay", "Relay")


@pytest.mark.asyncio
async def test_a_title_that_is_an_address_loses_its_credentials() -> None:
    secret = "x" * 12
    address = f"https://reader:{secret}@example.com/article"
    with _world(_response(200, PAGE)) as kb:
        answer = await _accept(title=address)

    row = kb.rows[answer.document_id]
    assert "example.com" in answer.title
    assert secret not in answer.title + row["metadata"]["title"] + row["content"]


@pytest.mark.asyncio
async def test_a_source_that_is_already_there_is_a_duplicate_not_an_error() -> None:
    with _world(_response(200, PAGE)) as kb:
        first = await _accept()
        again = await _accept()

    assert (again.success, again.status, again.document_id) == (True, "duplicate", first.document_id)
    assert len(kb.rows) == 1


@pytest.mark.asyncio
async def test_a_page_stored_only_in_part_says_how_much_is_stored() -> None:
    part = {"status": "partial", "fact_id": "f1", "document_id": "f1", "chunks_stored": 1, "chunks_total": 3}
    with _world(_response(200, PAGE)) as kb:
        kb.add_document = AsyncMock(return_value=part)
        answer = await _accept()

    assert (answer.status, answer.chunks_stored, answer.chunks_total) == ("partial", 1, 3)


@pytest.mark.asyncio
async def test_a_repeat_of_a_long_page_is_a_duplicate() -> None:
    """A long page is stored in parts and answers ``success`` also when every part of it was there."""
    first = {"status": "success", "fact_id": "f1", "fact_ids": ["f1", "f2"], "chunks_stored": 2, "chunks_total": 2}
    again = {**first, "duplicate_chunks": [(0, "f1"), (1, "f2")], "already_whole": True}
    with _world(_response(200, PAGE)) as kb:
        kb.add_document = AsyncMock(side_effect=[first, again])
        assert (await _accept()).status == "success"
        assert (await _accept()).status == "duplicate"


@pytest.mark.asyncio
async def test_an_address_that_is_not_public_is_refused() -> None:
    with _world(_response(200, PAGE)) as kb, pytest.raises(HTTPException) as refused:
        await _accept("http://127.0.0.1/admin")

    assert (refused.value.status_code, refused.value.detail) == (400, "Request failed")
    assert not kb.asked and not kb.rows


@pytest.mark.asyncio
async def test_a_redirect_to_a_public_page_is_stored_under_the_accepted_address() -> None:
    moved = "https://www.example.com/article"
    with _world(_redirect(moved), **{moved: _response(200, PAGE)}) as kb:
        answer = await _accept()

    assert kb.asked == [URL, moved]
    metadata = kb.rows[answer.document_id]["metadata"]
    assert (metadata["source"], metadata["url"]) == (URL, URL)


@pytest.mark.asyncio
async def test_the_address_a_page_finally_came_from_is_recorded() -> None:
    moved = "https://www.example.com/article"
    with _world(_redirect(moved), **{moved: _response(200, PAGE)}) as kb:
        answer = await _accept()
    assert kb.rows[answer.document_id]["metadata"]["final_url"] == moved

    with _world(_response(200, PAGE)) as kb:
        answer = await _accept()
    assert "final_url" not in kb.rows[answer.document_id]["metadata"]


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["http://127.0.0.1/admin", "ftp://example.com/file", "file:///etc/hosts"])
async def test_a_redirect_the_guard_does_not_allow_is_refused(target) -> None:
    with _world(_redirect(target)) as kb, pytest.raises(HTTPException) as refused:
        await _accept()

    assert (refused.value.status_code, refused.value.detail) == (400, "Request failed")
    assert kb.asked == [URL] and not kb.rows


def _chain(hops: int) -> tuple:
    """The answer of the accepted address and the further ones, for *hops* redirects before the page."""
    stops = [URL, *(f"https://example.com/{index}" for index in range(1, hops + 1))]
    answers = {here: _redirect(there) for here, there in zip(stops, stops[1:])}
    answers[stops[-1]] = _response(200, PAGE)
    return answers.pop(URL), answers


@pytest.mark.asyncio
async def test_redirects_are_followed_up_to_the_guards_limit_and_no_further() -> None:
    first, more = _chain(5)
    with _world(first, **more):
        assert (await _accept()).status == "success"

    first, more = _chain(6)
    with _world(first, **more) as kb, pytest.raises(HTTPException) as refused:
        await _accept()
    assert (refused.value.status_code, refused.value.detail) == (400, "Request failed")
    assert not kb.rows


@pytest.mark.asyncio
async def test_the_size_limit_holds_on_the_page_a_redirect_ends_at() -> None:
    moved = "https://www.example.com/article"
    with patch.object(knowledge_url_page, "WEB_FETCH_MAX_BYTES", len(PAGE) - 1):
        with _world(_redirect(moved), **{moved: _response(200, PAGE)}) as kb, pytest.raises(UploadRejection) as refused:
            await _accept()

    assert (refused.value.status_code, refused.value.detail_code) == (413, "upload.too_large")
    assert not kb.rows


@pytest.mark.asyncio
async def test_a_page_over_the_size_limit_is_refused_not_shortened() -> None:
    with patch.object(knowledge_url_page, "WEB_FETCH_MAX_BYTES", len(PAGE) - 1):
        with _world(_response(200, PAGE)) as kb, pytest.raises(UploadRejection) as refused:
            await _accept()
    assert (refused.value.status_code, refused.value.detail_code) == (413, "upload.too_large")
    assert not kb.rows

    with patch.object(knowledge_url_page, "WEB_FETCH_MAX_BYTES", len(PAGE)):
        with _world(_response(200, PAGE)) as kb:
            assert (await _accept()).status == "success"


@pytest.mark.asyncio
async def test_what_is_neither_a_page_nor_text_is_refused() -> None:
    with _world(_response(200, b"%PDF-1.7 ...", "application/pdf")) as kb, pytest.raises(UploadRejection) as refused:
        await _accept()

    assert (refused.value.status_code, refused.value.detail_code) == (415, "upload.unsupported_type")
    assert not kb.rows


@pytest.mark.asyncio
@pytest.mark.parametrize("content_type", ["application/rss+xml", "text/csv"])
async def test_a_feed_and_other_text_are_stored_as_text(content_type) -> None:
    body = b"<rss><channel><title>Relay restarts at three</title></channel></rss>"
    with _world(_response(200, body, content_type)) as kb:
        answer = await _accept()

    assert "Relay restarts at three" in kb.rows[answer.document_id]["content"]


@pytest.mark.asyncio
async def test_an_image_that_is_written_in_xml_is_refused() -> None:
    with _world(_response(200, b"<svg/>", "image/svg+xml")) as kb, pytest.raises(UploadRejection) as refused:
        await _accept()

    assert (refused.value.status_code, refused.value.detail_code) == (415, "upload.unsupported_type")
    assert not kb.rows


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fetched, detail",
    [
        (_response(503), "HTTP 503"),
        (aiohttp.ClientError("connect to internal-name failed"), "Failed to fetch URL"),
        (TimeoutError(), "Failed to fetch URL"),
    ],
    ids=["status", "connection", "timeout"],
)
async def test_an_upstream_failure_is_told_without_the_exception_text(fetched, detail) -> None:
    with _world(fetched) as kb, pytest.raises(HTTPException) as refused:
        await _accept()

    assert (refused.value.status_code, refused.value.detail) == (400, detail)
    assert not kb.rows


def test_the_route_needs_an_administrator() -> None:
    """The route declares ``check_admin_permission``. Here that name is the suite's stand-in, which admits everyone."""
    mounted = [
        m for m in effective_routes(mod.router) if getattr(m.route, "endpoint", None) is mod.add_url_to_knowledge
    ]
    assert check_admin_permission in [d.call for d in mounted[0].route.dependant.dependencies]


@pytest.mark.asyncio
async def test_a_person_who_is_not_an_administrator_is_refused(monkeypatch) -> None:
    """The real ``check_admin_permission``, from the real ``auth_middleware``; who is signed in is a stand-in."""
    monkeypatch.setattr("services.mcp_admin_access.admin_gate_caller", AsyncMock(return_value={"role": "user"}))
    monkeypatch.setattr("auth_rbac.audit_role_denied", MagicMock())
    real = load_real_auth_middleware()
    monkeypatch.setitem(sys.modules, "auth_middleware", real)
    monkeypatch.setattr(real, "admit_opted_in_service", AsyncMock(return_value=None))

    with pytest.raises(HTTPException) as refused:
        await real.check_admin_permission(MagicMock())

    assert refused.value.status_code == 403
