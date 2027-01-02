# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24183, #24189: which sources the next run of a connector reads again, after a run that did not store them all."""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fakeredis.aioredis import FakeRedis

from knowledge.connectors.base import AbstractConnector
from knowledge.connectors.confluence import ConfluenceConnector
from knowledge.connectors.file_server import FileServerConnector
from knowledge.connectors.gitlab import GiteaConnector, GitLabConnector
from knowledge.connectors.jira import JiraConnector
from knowledge.connectors.models import ConnectorConfig, ContentResult, SourceInfo
from knowledge.connectors.nextcloud import NextcloudConnector
from knowledge.connectors.notion import NotionConnector
from knowledge.connectors.slack import SlackConnector, _message_version
from knowledge.connectors.web_crawler import WebCrawlerConnector
from web_fetch.types import ERR_CONNECTION, ERR_HTTP_ERROR, FetchResult

SINCE = datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def redis(monkeypatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr("autobot_shared.redis_client.get_async_redis_client", AsyncMock(return_value=fake))
    monkeypatch.setattr("autobot_shared.redis_client.get_redis_client", lambda **_: fake)
    return fake


def _config(connector_id: str = "c1", last_sync_at: datetime | None = None, **config) -> ConnectorConfig:
    return ConnectorConfig(
        connector_id=connector_id, connector_type="t", name="t", config=config, last_sync_at=last_sync_at
    )


class _Store:
    """The knowledge base behind the connectors; it fails for the texts in ``fails``."""

    def __init__(self) -> None:
        self.fails: dict[str, BaseException] = {}

    async def store_fact(self, content: str, _metadata: dict, *, fact_id: str) -> dict[str, str]:
        if content in self.fails:
            raise self.fails[content]
        return {"status": "success", "fact_id": fact_id}


@pytest.fixture(autouse=True)
def store(monkeypatch) -> _Store:
    kb = _Store()
    monkeypatch.setattr("knowledge.get_knowledge_base", AsyncMock(return_value=kb))
    return kb


class _Files(AbstractConnector):
    """Files with a last-modified time, found by the base class's own comparison; the text is the file's name."""

    connector_type = "marks-test"

    def __init__(self, files: dict[str, str], since: datetime | None = None) -> None:
        super().__init__(_config(last_sync_at=since))
        self.files, self.read = files, []
        self._write_progress = AsyncMock()

    async def test_connection(self) -> bool:
        return True

    async def discover_sources(self) -> list[SourceInfo]:
        return []

    async def _list_all_files(self) -> list[dict[str, str]]:
        return [{"id": name, "modifiedTime": when} for name, when in self.files.items()]

    async def detect_changes(self, since=None):
        return await self._detect_changes_via_file_listing(since)

    async def fetch_content(self, source_id: str) -> ContentResult:
        name = source_id.rsplit(":", 1)[1]
        self.read.append(name)
        await self._store_ts(source_id, self.files[name])
        return ContentResult(source_id=source_id, content=name, content_type="text/plain")


@pytest.mark.parametrize("a_now, read", [("2026-02-01", ["b"]), ("2026-02-02", ["a", "b"])], ids=["same", "changed"])
async def test_after_a_partial_run_only_the_failed_and_the_changed_source_is_read(store, a_now, read) -> None:
    store.fails = {"b": RuntimeError("store down")}
    first = _Files({"a": "2026-02-01", "b": "2026-02-01"})
    assert (await first.sync()).status == "partial"
    assert first.read == ["a", "b"]

    store.fails = {}
    second = _Files({"a": a_now, "b": "2026-02-01"})
    result = await second.sync()
    assert (result.status, second.read) == ("success", read)


async def test_a_source_stored_while_another_one_fails_is_not_read_again(store) -> None:
    """Two are read at once: *a* begins first, and ends after *b* failed."""
    files = {"a": "2026-02-01", "b": "2026-02-01"}
    store.fails = {"b": RuntimeError("store down")}
    first = _Files(files)
    first.config.max_concurrency = 2
    b_is_done, process = asyncio.Event(), first._process_change

    async def a_ends_after_b(change, result):
        if change.source_id.endswith(":a"):
            await b_is_done.wait()
        await process(change, result)
        b_is_done.set()

    first._process_change = a_ends_after_b
    result = await first.sync()
    assert (result.status, result.added, result.sources_done, result.sources_failed) == ("partial", 1, 2, 1)

    store.fails = {}
    second = _Files(files)
    assert (await second.sync()).status == "success"
    assert second.read == ["b"]


@pytest.mark.parametrize("a_now, read", [("2026-02-01", ["b"]), ("2026-02-02", ["a", "b"])], ids=["same", "changed"])
async def test_after_a_run_that_stopped_before_its_end_the_changed_source_is_read(store, a_now, read) -> None:
    first = _Files({"a": "2026-02-01", "b": "2026-02-01"})
    fetch = first.fetch_content

    async def _stopped_at_b(source_id: str) -> ContentResult:
        if source_id.endswith(":b"):
            asyncio.current_task().cancel()  # the run itself is stopped
            await asyncio.sleep(0)
        return await fetch(source_id)

    first.fetch_content = _stopped_at_b
    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(first.sync())

    second = _Files({"a": a_now, "b": "2026-02-01"})
    result = await second.sync()
    assert (result.status, second.read) == ("success", read)


async def test_a_source_that_was_not_stored_is_found_again_by_an_incremental_run(store) -> None:
    files = {"a": "2026-02-01", "b": "2026-02-01"}
    store.fails = {"b": RuntimeError("store down")}
    first = _Files(files, since=SINCE)
    assert (await first.sync()).status == "partial"

    store.fails = {}
    second = _Files(files, since=SINCE)
    assert (await second.sync()).status == "success"
    assert second.read == ["b"]
    third = _Files(files, since=SINCE)
    assert (await third.sync()).status == "success"
    assert third.read == []


def _confluence() -> ConfluenceConnector:
    made = ConfluenceConnector(_config(base_url="https://wiki.example.com", space_keys=["S"]))
    page = {"id": "1", "version": {"when": "v1"}}
    made._list_pages = AsyncMock(return_value=[page])
    made._get = AsyncMock(return_value={"status_code": 200, "body": page})
    return made


def _jira() -> JiraConnector:
    made = JiraConnector(_config(base_url="https://jira.example.com", project_keys=["P"]))
    made._search = AsyncMock(return_value=[{"key": "P-1", "fields": {"updated": "v1"}}])
    return made


def _notion(connector_id: str = "c1") -> NotionConnector:
    made = NotionConnector(_config(connector_id, database_ids=["d"]))
    made._query_all_pages = AsyncMock(return_value=[{"id": "p1", "last_edited_time": "v1"}])
    return made


def _gitlab() -> GitLabConnector:
    made = GitLabConnector(_config(project_ids=["7"], sync_merge_requests=False))
    made._paginate = AsyncMock(return_value=[{"iid": 1, "updated_at": "v1"}])
    made._gl_get = AsyncMock(return_value={"status_code": 200, "body": {"id": 7}})  # the project's record
    return made


def _gitea() -> GiteaConnector:
    made = GiteaConnector(_config(gitea_url="https://git.example.com", repos=["o/r"], sync_merge_requests=False))
    made._paginate = AsyncMock(return_value=[{"number": 1, "updated_at": "v1"}])
    made._gitea_get = AsyncMock(return_value={"status_code": 200, "body": {"id": 7}})  # the repository's record
    return made


@pytest.mark.parametrize("make", [_confluence, _jira, _notion, _gitlab, _gitea])
@pytest.mark.parametrize("since", [None, SINCE], ids=["first", "incremental"])
async def test_listing_the_changes_notes_nothing_and_names_each_version(make, since, redis) -> None:
    for _ in range(2):  # the second look finds the source again: it was not read
        assert [c.version for c in await make().detect_changes(since)] == ["v1"]
    assert await redis.keys("*") == []


async def test_a_file_of_a_repository_has_the_hash_of_its_content_as_version() -> None:
    gitlab, gitea = _gitlab(), _gitea()
    gitlab._paginate = AsyncMock(return_value=[{"type": "blob", "path": "a.md", "id": "h1"}])
    gitea._paginate = AsyncMock(return_value=[{"tree": [{"type": "blob", "path": "a.md", "sha": "h2"}]}])
    found = await gitlab._changed_files("7", SINCE) + await gitea._changed_files("o", "r", SINCE)
    assert [c.version for c in found] == ["h1", "h2"]


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


async def test_a_changed_file_has_a_new_version(tmp_path) -> None:
    _write(tmp_path / "a.md", "one")
    connector = FileServerConnector(_config(base_path=str(tmp_path)))
    before = await connector.detect_changes(None)
    _write(tmp_path / "a.md", "one and two")
    after = await connector.detect_changes(None)
    assert before[0].source_id == after[0].source_id and before[0].version != after[0].version


async def test_an_edited_message_is_listed_with_a_new_version() -> None:
    connector = SlackConnector(_config(channel_ids=["C1"]))
    edited = "%d" % (SINCE.timestamp() + 60)
    connector._history = AsyncMock(return_value=[{"ts": "1", "edited": {"ts": edited}}])
    assert [c.version for c in await connector.detect_changes(SINCE)] == [edited]


def test_a_message_has_a_new_version_when_it_is_edited_or_answered() -> None:
    versions = [
        _message_version({"ts": "1", **more})
        for more in ({}, {"edited": {"ts": "2"}}, {"latest_reply": "3"}, {"edited": {"ts": "2"}, "latest_reply": "3"})
    ]
    assert versions == ["", "2", "3", "2 3"]


def _answers(connector: AbstractConnector, name: str, body: dict) -> AsyncMock:
    asked = AsyncMock(return_value={"status_code": 200, "body": body})
    setattr(connector, name, asked)
    return asked


async def test_a_page_whose_text_was_read_is_not_found_again_and_one_without_it_is() -> None:
    connector = _notion()
    page = {"status_code": 200, "body": {"last_edited_time": "v1", "properties": {}}}
    connector._notion_request = AsyncMock(side_effect=[page, {"status_code": 403}])  # 429 would be tried again
    assert await connector.fetch_content("p1") is None
    assert len(await connector.detect_changes(SINCE)) == 1

    _answers(connector, "_notion_request", {"last_edited_time": "v1", "properties": {}, "results": []})
    assert await connector.fetch_content("p1") is not None
    assert await connector.detect_changes(SINCE) == []


@pytest.mark.parametrize("make, request_name", [(_gitlab, "_gl_get"), (_gitea, "_gitea_get")])
async def test_an_issue_that_was_read_is_not_found_again(make, request_name) -> None:
    connector = make()
    found = await connector.detect_changes(SINCE)
    _answers(connector, request_name, {"title": "t", "updated_at": "v1", "description": None, "body": ""})
    assert await connector.fetch_content(found[0].source_id) is not None
    assert await connector.detect_changes(SINCE) == []


async def test_a_message_whose_replies_cannot_be_read_is_not_read() -> None:
    connector = SlackConnector(_config(channel_ids=["C1"], sync_threads=True))
    connector._history = AsyncMock(return_value=[{"ts": "1", "thread_ts": "1", "reply_count": 2, "text": "t"}])
    connector._slack_post = AsyncMock(return_value={"status_code": 200, "body": {"ok": False}})
    with pytest.raises(RuntimeError):
        await connector.fetch_content("slack:c1:channel:C1:ts:1")


async def test_a_web_address_counts_as_read_only_when_its_pages_are_stored() -> None:
    urls = ["https://a.example.com", "https://b.example.com", "https://c.example.com"]

    def _crawler(broken: str, cut_off: str = "") -> tuple[WebCrawlerConnector, AsyncMock]:
        async def _pages(seed, *_) -> list[FetchResult]:
            if seed == cut_off:
                raise asyncio.CancelledError()
            return [FetchResult(url=seed, success=True, markdown=seed)]

        async def _keep(content: ContentResult) -> str:
            if content.content == broken:
                raise RuntimeError("store down")
            return "success"

        made = WebCrawlerConnector(_config(urls=urls, respect_robots=False))
        made._ingest_content = _keep
        made._crawl_seed = AsyncMock(side_effect=_pages)
        return made, made._crawl_seed

    first, _ = _crawler(broken=urls[0], cut_off=urls[2])  # only a cut-off run is resumed (#24392)
    with pytest.raises(asyncio.CancelledError):
        await first.sync()
    second, crawled = _crawler(broken="")
    assert (await second.sync()).status == "success"
    assert [call.args[0] for call in crawled.call_args_list] == [urls[0], urls[2]]


@pytest.mark.parametrize(
    "url, failure, read",
    [
        ("https://a.example.com/gone", {"error_code": ERR_HTTP_ERROR, "status_code": 404}, True),
        ("https://a.example.com/slow", {"error_code": ERR_HTTP_ERROR, "status_code": 503}, False),
        ("https://a.example.com/large", {"error_code": ERR_CONNECTION}, True),
        ("https://a.example.com", {"error_code": ERR_CONNECTION}, False),
    ],
)
async def test_only_a_failure_that_can_pass_holds_a_web_address_back(url: str, failure: dict, read: bool) -> None:
    """A dead link must not use up the page budget in every run, so that the next address is never reached."""
    seed = "https://a.example.com"
    connector = WebCrawlerConnector(_config(urls=[seed], respect_robots=False))
    connector._crawl_seed = AsyncMock(return_value=[FetchResult(url=url, success=False, **failure)])
    connector._write_checkpoint = AsyncMock(wraps=connector._write_checkpoint)
    assert (await connector.sync()).status == "partial"
    assert connector._write_checkpoint.await_count == int(read)  # what a cut-off run would leave (#24392)


async def test_a_page_that_two_connectors_share_is_read_by_both() -> None:
    first, second = _notion("c1"), _notion("c2")
    await first._store_ts("p1", "v1")
    assert await first.detect_changes(SINCE) == []
    assert [c.source_id for c in await second.detect_changes(SINCE)] == ["p1"]


async def test_a_nextcloud_file_is_read_again_only_when_it_changed(monkeypatch) -> None:
    connector = NextcloudConnector(_config(nextcloud_url="https://cloud.example.com", username="u", password="x" * 12))
    answer = SimpleNamespace(
        status=200,
        headers={"Content-Type": "text/plain", "Last-Modified": "Sun, 01 Feb 2026 10:00:00 GMT"},
        read=AsyncMock(return_value=b"text"),
    )

    @asynccontextmanager
    async def _request(*_, **__):
        yield answer

    client = SimpleNamespace(tracked_request=_request)
    monkeypatch.setattr("knowledge.connectors.nextcloud.get_http_client", lambda: client)
    source_id = "nextcloud:c1:file:a.txt"

    def _listed(modified: str) -> None:
        when = connector._parse_http_date(modified)
        found = SourceInfo(source_id, "a.txt", "a.txt", "text/plain", size_bytes=4, last_modified=when)
        connector.discover_sources = AsyncMock(return_value=[found])

    _listed("Sun, 01 Feb 2026 10:00:00 GMT")
    assert [c.change_type for c in await connector.detect_changes(SINCE)] == ["added"]
    assert await connector.fetch_content(source_id) is not None
    assert await connector.detect_changes(SINCE) == []
    _listed("Mon, 02 Feb 2026 10:00:00 GMT")
    assert [c.change_type for c in await connector.detect_changes(SINCE)] == ["modified"]


# ===== #24392: a start address that changed after a run was cut off is not skipped on an old mark =====


_A, _B = "https://a.example.com", "https://b.example.com"


def _resuming_crawler(site: dict, stored: list, cut_off: str = "", broken: str = "") -> WebCrawlerConnector:
    """A crawler over *site* (address to text) that notes in *stored* every text it stores."""

    async def _pages(seed, *_) -> list[FetchResult]:
        if seed == cut_off:
            raise asyncio.CancelledError()
        return [FetchResult(url=seed, success=True, markdown=site[seed])]

    async def _keep(content: ContentResult) -> str:
        if content.content == broken:
            raise RuntimeError("store down")
        stored.append(content.content)
        return "success"

    config = ConnectorConfig(
        connector_id="wc", connector_type="web_crawler", name="wc", config={"urls": [_A, _B], "respect_robots": False}
    )
    connector = WebCrawlerConnector(config)
    connector._crawl_seed = AsyncMock(side_effect=_pages)
    connector._ingest_content = _keep
    return connector


async def _cut_off_after_first(site: dict) -> None:
    with pytest.raises(asyncio.CancelledError):
        await _resuming_crawler(site, [], cut_off=_B).sync()


def _seconds_later(monkeypatch, seconds: int) -> None:
    now = time.time() + seconds
    monkeypatch.setattr("time.time", lambda: now)


async def test_a_changed_start_address_is_read_again_when_the_mark_is_old(monkeypatch) -> None:
    site, stored = {_A: "first", _B: "other"}, []
    await _cut_off_after_first(site)
    site[_A] = "changed"
    _seconds_later(
        monkeypatch, 3 * 3600
    )  # past the two hours a mark without a version counts, inside the checkpoint's day

    assert (await _resuming_crawler(site, stored).sync()).status == "success"

    assert stored == ["changed", "other"]


async def test_a_run_that_resumes_soon_does_not_start_from_zero(monkeypatch) -> None:
    site, stored = {_A: "first", _B: "other"}, []
    await _cut_off_after_first(site)
    _seconds_later(monkeypatch, 60)

    result = await _resuming_crawler(site, stored).sync()

    assert (result.status, result.resumed_from_checkpoint, stored) == ("success", True, ["other"])


async def test_a_run_that_ended_with_an_error_is_not_resumed() -> None:
    site, stored = {_A: "first", _B: "other"}, []
    assert (await _resuming_crawler(site, [], broken="other").sync()).status == "partial"
    site[_A] = "changed"

    assert (await _resuming_crawler(site, stored).sync()).status == "success"

    assert stored == ["changed", "other"]


async def test_a_mark_without_a_time_does_not_count() -> None:
    """As written before #24392: how old it is cannot be told."""
    connector = _resuming_crawler({}, [])
    await connector._write_checkpoint("versioned", "v1")
    from autobot_shared.redis_client import get_async_redis_client

    await (await get_async_redis_client()).hset(connector._checkpoint_key(), "undated", "")

    assert await connector._read_checkpoint() == {"versioned": "v1"}
