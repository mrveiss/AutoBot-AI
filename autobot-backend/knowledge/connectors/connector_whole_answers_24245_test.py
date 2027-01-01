# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24245: HTTP 200 alone is no whole answer. One that holds less than it should never counts as complete."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fakeredis.aioredis import FakeRedis

from knowledge.connectors.base import RetryableError
from knowledge.connectors.confluence import ConfluenceConnector
from knowledge.connectors.file_server import FileServerConnector
from knowledge.connectors.gdrive import GoogleDriveConnector
from knowledge.connectors.gitlab import GiteaConnector, GitLabConnector
from knowledge.connectors.jira import JiraConnector
from knowledge.connectors.listing import noting_listing_gaps
from knowledge.connectors.models import ConnectorConfig
from knowledge.connectors.nextcloud import NextcloudConnector
from knowledge.connectors.notion import NotionConnector
from knowledge.connectors.onedrive import OneDriveConnector
from knowledge.connectors.slack import SlackConnector

SINCE = datetime(2026, 1, 1, tzinfo=timezone.utc)
_RECORD = {"id": 7}
_LINK = "https://graph.microsoft.com/v1.0/me/drive/root/children?$skiptoken=a"


@pytest.fixture(autouse=True)
def redis(monkeypatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr("autobot_shared.redis_client.get_async_redis_client", AsyncMock(return_value=fake))
    return fake


def _answers(made, name: str, *bodies):
    """*made* with its request method *name* giving HTTP 200 with each of *bodies*, in turn; then it is an error."""
    setattr(made, name, AsyncMock(side_effect=[{"status_code": 200, "body": body} for body in bodies]))
    return made


def _config(**config) -> ConnectorConfig:
    return ConnectorConfig(connector_id="c1", connector_type="t", name="t", config=config, last_sync_at=SINCE)


_ONLY_ISSUES = {"sync_merge_requests": False}
_ASKS = {  # a connector with one listing, its request method, and what is asked before the listing
    "slack": (lambda: SlackConnector(_config(channel_ids=["C1"])), "_slack_post", []),
    "jira": (lambda: JiraConnector(_config(project_keys=["P"])), "_post", []),
    "gitlab": (lambda: GitLabConnector(_config(project_ids=["7"], **_ONLY_ISSUES)), "_gl_get", [_RECORD]),
    "gitlab-projects": (lambda: GitLabConnector(_config()), "_gl_get", []),
    "gitea": (lambda: GiteaConnector(_config(repos=["o/r"], **_ONLY_ISSUES)), "_gitea_get", [_RECORD]),
    "confluence": (lambda: ConfluenceConnector(_config(space_keys=["S"])), "_get", []),
    "notion": (lambda: NotionConnector(_config(database_ids=["d"])), "_notion_request", []),
    "gdrive": (lambda: GoogleDriveConnector(_config(sync_subfolders=False)), "_drive_request", []),
    "onedrive": (lambda: OneDriveConnector(_config()), "_graph_request", []),
}


async def _run(name: str, *bodies):
    make, request, first = _ASKS[name]
    return await _answers(make(), request, *first, *bodies).sync()


def _has_a_gap(result) -> bool:
    return result.status == "partial" and any("not read to its end" in error for error in result.errors)


@pytest.mark.parametrize("name", _ASKS)
async def test_a_listing_without_its_list_is_no_success(name) -> None:
    assert _has_a_gap(await _run(name, {"ok": True}))


_SLACK, _NEXT = {"ok": True, "messages": []}, "response_metadata"
_UNFINISHED = {
    "jira-says-there-is-more": ("jira", [{"issues": [], "isLast": False}]),
    "notion-says-there-is-more": ("notion", [{"results": [], "has_more": True, "next_cursor": None}]),
    "slack-says-there-is-more": ("slack", [{**_SLACK, "has_more": True}]),
    "confluence-empty-with-a-next-link": ("confluence", [{"results": [], "_links": {"next": "/x"}}]),
    "notion-cursor-again": ("notion", [{"results": [], "has_more": True, "next_cursor": "a"}] * 2),
    "slack-cursor-again": ("slack", [{**_SLACK, _NEXT: {"next_cursor": "a"}}] * 2),
    "gdrive-token-again": ("gdrive", [{"files": [], "nextPageToken": "a"}] * 2),
    "onedrive-link-again": ("onedrive", [{"value": [], "@odata.nextLink": _LINK}] * 2),
}


@pytest.mark.parametrize("name, bodies", _UNFINISHED.values(), ids=_UNFINISHED)
async def test_a_listing_that_does_not_come_to_its_end_is_no_success(name, bodies) -> None:
    assert _has_a_gap(await _run(name, *bodies))


_FINISHED = {
    "notion": [{"results": [], "has_more": True, "next_cursor": "a"}, {"results": [], "has_more": False}],
    "slack": [{**_SLACK, "has_more": True, _NEXT: {"next_cursor": "a"}}, {**_SLACK, "has_more": False}],
    "gdrive": [{"files": [], "nextPageToken": "a"}, {"files": []}],
    "onedrive": [{"value": [], "@odata.nextLink": _LINK}, {"value": []}],
    "confluence": [{"results": []}],
    "gitlab": [[]],
    "gitea": [[]],
}


@pytest.mark.parametrize("name", _FINISHED)
async def test_contrast_a_listing_read_to_its_end_is_a_success(name) -> None:
    assert (await _run(name, *_FINISHED[name])).status == "success"


async def test_a_confluence_batch_the_server_made_smaller_is_not_the_last_one() -> None:
    connector = ConfluenceConnector(_config(space_keys=["S"], page_size=100))
    first, second = ({"results": [{"id": i} for i in ids], "limit": 2} for ids in (("1", "2"), ("3",)))
    _answers(connector, "_get", first, second)

    assert [page["id"] for page in await connector._list_pages("S")] == ["1", "2", "3"]
    assert "start=2&" in connector._get.await_args.args[0], "the next batch begins after what was given"


async def test_a_confluence_version_that_is_not_in_the_answer_is_a_gap() -> None:
    connector = ConfluenceConnector(_config(space_keys=["S"]))
    _answers(connector, "_get", {"results": [{"id": "1"}]}, {})

    assert _has_a_gap(await connector.sync())


_ONE = "c1:project:7"
_RECORDS = {
    "jira": ("jira", "_get", "jira:c1:issue:P-1"),
    "confluence": ("confluence", "_get", "confluence:c1:page:1"),
    "notion": ("notion", "_notion_request", "p1"),
    "gitlab-issue": ("gitlab", "_gl_get", f"gitlab:{_ONE}:issue:1"),
    "gitlab-mr": ("gitlab", "_gl_get", f"gitlab:{_ONE}:mr:1"),
    "gitea-issue": ("gitea", "_gitea_get", "gitea:c1:repo:o:r:issue:1"),
    "gitea-pr": ("gitea", "_gitea_get", "gitea:c1:repo:o:r:pr:1"),
}


@pytest.mark.parametrize("name, request_name, source_id", _RECORDS.values(), ids=_RECORDS)
async def test_a_record_without_its_fields_gives_no_text_to_store(name, request_name, source_id, redis) -> None:
    connector = _answers(_ASKS[name][0](), request_name, {}, {"results": []})

    assert await connector.fetch_content(source_id) is None, "it would replace the text that is stored"
    assert await redis.keys("*") == [], "the source would count as read"


_GITLAB = {"title": "t", "updated_at": "v1"}
_ONLY_A_HEADER = {  # a record of which the text would be a bare header, and the field that is missing
    "jira": ("jira", "_get", "jira:c1:issue:P-1", {"fields": {"updated": "v1"}}, "fields.summary"),
    "gitlab-issue": ("gitlab", "_gl_get", f"gitlab:{_ONE}:issue:1", _GITLAB, "description"),
    "gitlab-mr": ("gitlab", "_gl_get", f"gitlab:{_ONE}:mr:1", _GITLAB, "description"),
    "gitea-issue": ("gitea", "_gitea_get", "gitea:c1:repo:o:r:issue:1", _GITLAB, "body"),
    "gitea-pr": ("gitea", "_gitea_get", "gitea:c1:repo:o:r:pr:1", _GITLAB, "body"),
}


@pytest.mark.parametrize("whole", [False, True], ids=["part", "contrast-whole"])
@pytest.mark.parametrize("name, request_name, source_id, part, missing", _ONLY_A_HEADER.values(), ids=_ONLY_A_HEADER)
async def test_a_record_that_gives_only_a_header_does_not_replace_the_text(
    name, request_name, source_id, part, missing, whole
) -> None:
    record = {**part, **({missing: ""} if whole else {})}
    if whole and missing == "fields.summary":
        record = {"fields": {**part["fields"], "summary": ""}}
    connector = _answers(_ASKS[name][0](), request_name, record)

    assert (await connector.fetch_content(source_id) is not None) is whole


_MISSING_TITLES = {
    "confluence": ("confluence", "_get", "confluence:c1:page:1", "title"),
    "notion": ("notion", "_notion_request", "p1", "properties"),
}


@pytest.mark.parametrize("whole", [False, True], ids=["part", "contrast-whole"])
@pytest.mark.parametrize("name, request_name, source_id, title", _MISSING_TITLES.values(), ids=_MISSING_TITLES)
async def test_a_page_without_its_title_does_not_replace_the_text(name, request_name, source_id, title, whole) -> None:
    page = {"body": {"storage": {"value": "text"}}, "version": {"when": "v1"}, "last_edited_time": "v1"}
    if whole:
        page[title] = {} if title == "properties" else "t"
    connector = _answers(_ASKS[name][0](), request_name, page, {"results": []})

    assert (await connector.fetch_content(source_id) is not None) is whole


_GDOC = {"mimeType": "application/vnd.google-apps.document", "modifiedTime": "v1"}
_DRIVE_RECORDS = {
    "a-google-doc-without-its-name": ("gdrive", "_drive_request", "gdrive:c1:file:f1", _GDOC),
    "contrast-gdrive-empty": ("gdrive", "_drive_request", "gdrive:c1:file:f1", {}),
    "contrast-onedrive-empty": ("onedrive", "_graph_request", "onedrive:c1:file:f1", {}),
}


@pytest.mark.parametrize("name, request_name, source_id, record", _DRIVE_RECORDS.values(), ids=_DRIVE_RECORDS)
async def test_a_file_without_its_details_gives_no_text_to_store(name, request_name, source_id, record, redis) -> None:
    """The contrast cases gave none before #24245 either: a file without a name had no type that is read."""
    connector = _ASKS[name][0]()
    answers = [{"status_code": 200, "body": record}, {"status_code": 200, "content": b"the text of the file"}]
    setattr(connector, request_name, AsyncMock(side_effect=answers))

    assert await connector.fetch_content(source_id) is None
    assert await redis.keys("*") == [], "the source would count as read"


def _comment(text: str) -> dict:
    return {"author": {"displayName": "A"}, "body": text}


@pytest.mark.parametrize(
    "last_total, read", [(3, True), (None, True), (4, False)], ids=["all", "no-total", "one-missing"]
)
async def test_the_comments_a_jira_issue_holds_only_in_part_are_read_to_the_end(last_total, read) -> None:
    part = {"comments": [_comment("one")], "total": 3}
    issue = {"fields": {"summary": "s", "updated": "v1", "comment": part}}
    pages = [{"comments": [_comment("one"), _comment("two")], "total": 3}]
    pages.append({"comments": [_comment("three")], "total": last_total})
    connector = _answers(JiraConnector(_config()), "_get", issue, *pages, {"comments": [], "total": last_total})

    content = await connector.fetch_content("jira:c1:issue:P-1")

    assert (content is not None) is read
    if read:
        assert content.metadata["comment_count"] == 3 and "three" in content.content
    assert "startAt=2&" in connector._get.await_args_list[2].args[0]


async def test_a_page_of_jira_comments_is_asked_for_again_when_the_server_is_busy() -> None:
    """Else one rate limit in a long issue makes the whole source fail."""
    issue = {"fields": {"summary": "s", "updated": "v1", "comment": {"comments": [], "total": 1}}}
    page = {"comments": [_comment("one")], "total": 1}
    connector = JiraConnector(_config())
    connector.backoff_time = lambda _attempt: 0
    answers = [{"status_code": 200, "body": issue}, RetryableError("busy"), {"status_code": 200, "body": page}]
    connector._get = AsyncMock(side_effect=answers)

    content = await connector.fetch_content("jira:c1:issue:P-1")

    assert content.metadata["comment_count"] == 1


async def test_contrast_jira_comments_without_a_total_are_taken_as_they_are() -> None:
    """Nothing in such an answer says that there is more, so no page is asked for."""
    issue = {"fields": {"summary": "s", "updated": "v1", "comment": {"comments": [_comment("one")]}}}
    connector = _answers(JiraConnector(_config()), "_get", issue)

    assert (await connector.fetch_content("jira:c1:issue:P-1")).metadata["comment_count"] == 1


_RECORD_CASES = {
    "gitlab": (lambda: GitLabConnector(_config(project_ids=["7"], **_ONLY_ISSUES)), "_gl_get"),
    "gitea": (lambda: GiteaConnector(_config(repos=["o/r"], **_ONLY_ISSUES)), "_gitea_get"),
}


@pytest.mark.parametrize("record", [(403, {}), (404, {}), (200, {})], ids=["refused", "unknown", "empty"])
@pytest.mark.parametrize("make, request_name", _RECORD_CASES.values(), ids=_RECORD_CASES)
async def test_a_project_whose_record_cannot_be_read_is_no_success_and_is_still_listed(
    make, request_name, record
) -> None:
    connector = make()
    answers = [{"status_code": record[0], "body": record[1]}, {"status_code": 200, "body": []}]
    setattr(connector, request_name, AsyncMock(side_effect=answers))

    assert _has_a_gap(await connector.sync())
    assert "/issues" in getattr(connector, request_name).await_args.args[0]


async def test_a_project_named_by_its_path_is_one_part_of_every_address() -> None:
    connector = GitLabConnector(_config(project_ids=["group/repo"], sync_files=True))
    connector._gl_get = AsyncMock(
        side_effect=lambda path: {"status_code": 200, "body": _RECORD if "?" not in path else []}
    )
    await connector.detect_changes(SINCE)
    await connector.discover_sources()
    for kind, name in (("issue", "1"), ("mr", "1"), ("file", "a.md")):
        await connector.fetch_content(f"gitlab:c1:project:group/repo:{kind}:{name}")

    asked = [call.args[0] for call in connector._gl_get.await_args_list]
    assert len(asked) == 11
    assert [path for path in asked if not path.startswith("/projects/group%2Frepo")] == []


async def test_a_raw_file_that_is_sent_as_json_keeps_its_text() -> None:
    connector = _answers(GitLabConnector(_config()), "_gl_get", {"name": "made-up"})

    content = await connector.fetch_content("gitlab:c1:project:7:file:package.json")

    assert '"name": "made-up"' in content.content


async def test_a_gitea_tree_without_entries_is_read_to_its_end() -> None:
    connector = GiteaConnector(_config(repos=["o/r"], sync_issues=False, sync_files=True, **_ONLY_ISSUES))
    _answers(connector, "_gitea_get", _RECORD, {"tree": None, "truncated": False})

    assert (await connector.sync()).status == "success"


_PROPERTIES = "<d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop></d:propstat>"
_RESPONSE = "<d:response><d:href>/remote.php/dav/files/u/%s</d:href>%s</d:response>"


@pytest.mark.parametrize(
    "answer, whole",
    [
        (_RESPONSE % ("", _PROPERTIES), True),
        (_RESPONSE % ("", _PROPERTIES) + _RESPONSE % ("a.md", "<d:status>HTTP/1.1 403 Forbidden</d:status>"), False),
        ("", False),
    ],
    ids=["an-empty-folder", "a-file-it-does-not-tell-about", "nothing-at-all"],
)
async def test_a_nextcloud_answer_counts_as_whole_only_when_it_tells_about_every_entry(
    monkeypatch, answer, whole
) -> None:
    @asynccontextmanager
    async def _request(*_, **__):
        text = AsyncMock(return_value=f'<?xml version="1.0"?><d:multistatus xmlns:d="DAV:">{answer}</d:multistatus>')
        yield SimpleNamespace(status=207, text=text)

    client = SimpleNamespace(tracked_request=_request)
    monkeypatch.setattr("knowledge.connectors.nextcloud.get_http_client", lambda: client)
    config = _config(nextcloud_url="https://cloud.example.com", username="u", password="x" * 12)

    result = await NextcloudConnector(config).sync()

    assert result.status == ("success" if whole else "partial")
    assert _has_a_gap(result) is not whole


@pytest.mark.parametrize("folder, whole", [("there", True), ("gone", False)])
async def test_a_base_folder_that_is_not_there_is_no_empty_one(tmp_path, folder, whole) -> None:
    (tmp_path / "there").mkdir()

    result = await FileServerConnector(_config(base_path=str(tmp_path / folder))).sync()

    assert result.status == ("success" if whole else "partial")


def _down_for(part: str, answer: dict, asked: list):
    """A request method that fails for each address or payload that names *part*, and gives *answer* to the others."""

    async def _request(*args, **kwargs) -> dict:
        asked.append(str((args, kwargs)))
        if part in asked[-1]:
            raise RetryableError("down", status_code=503)
        return {"status_code": 200, "body": answer(args) if callable(answer) else answer}

    return _request


_ISSUE = {"iid": 1, "number": 1, "title": "t", "updated_at": "2026-02-01"}
_TWO_PLACES = {  # a connector with two places to list, its request method, the one that is down, what the other gives
    "gitlab-project-record": (
        lambda: GitLabConnector(_config(project_ids=["down", "up"], **_ONLY_ISSUES)),
        "_gl_get",
        "/projects/down",
        lambda args: _RECORD if "?" not in args[0] else [_ISSUE] if args[0].endswith("page=1") else [],
    ),
    "gitea-repository-record": (
        lambda: GiteaConnector(_config(repos=["o/down", "o/up"], **_ONLY_ISSUES)),
        "_gitea_get",
        "/repos/o/down",
        lambda args: _RECORD if "?" not in args[0] else [_ISSUE] if args[0].endswith("page=1") else [],
    ),
    "confluence-space": (
        lambda: ConfluenceConnector(_config(space_keys=["down", "up"])),
        "_get",
        "spaceKey=down",
        lambda args: {"results": [{"id": "1"}]} if "spaceKey" in args[0] else {"version": {"when": "v1"}},
    ),
    "confluence-version-of-one-page": (
        lambda: ConfluenceConnector(_config(space_keys=["S"])),
        "_get",
        "/content/down",
        lambda args: (
            {"results": [{"id": "down"}, {"id": "1"}]} if "spaceKey" in args[0] else {"version": {"when": "v1"}}
        ),
    ),
    "slack-channel": (
        lambda: SlackConnector(_config(channel_ids=["down", "up"])),
        "_slack_post",
        "down",
        {"ok": True, "messages": [{"ts": "1800000000.1", "text": "t"}]},
    ),
}


@pytest.mark.parametrize("make, request_name, down, answer", _TWO_PLACES.values(), ids=_TWO_PLACES)
async def test_a_place_that_cannot_be_asked_is_a_gap_and_the_next_one_is_listed(
    monkeypatch, make, request_name, down, answer
) -> None:
    connector, asked = make(), []
    connector.backoff_time = lambda _attempt: 0
    monkeypatch.setattr(connector, request_name, _down_for(down, answer, asked))

    with noting_listing_gaps() as gaps:
        changes = await connector.detect_changes(SINCE)

    assert gaps and all("HTTP 503" in gap for gap in gaps)
    assert len(changes) == 1, "what the other place has is taken in"


@pytest.mark.parametrize("error", [RetryableError("down", status_code=503), TimeoutError()], ids=["down", "no-answer"])
@pytest.mark.parametrize("name", ["jira", "notion"])
async def test_a_search_that_fails_for_good_is_a_gap(name, error) -> None:
    connector = _ASKS[name][0]()
    connector.backoff_time = lambda _attempt: 0
    setattr(connector, _ASKS[name][1], AsyncMock(side_effect=error))

    assert _has_a_gap(await connector.sync())


async def test_a_server_that_is_down_is_not_asked_five_times_for_every_project() -> None:
    connector = GitLabConnector(_config(project_ids=["1", "2"], **_ONLY_ISSUES))
    connector.backoff_time = lambda _attempt: 0
    connector._gl_get = AsyncMock(side_effect=RetryableError("down", status_code=503))

    assert _has_a_gap(await connector.sync())
    assert connector._gl_get.await_count == 5 + 3 * 2, "two records and two listings, the first tried to the end"


async def test_contrast_an_error_of_our_own_still_ends_the_run() -> None:
    connector = GitLabConnector(_config(project_ids=["1"], **_ONLY_ISSUES))
    connector._gl_get = AsyncMock(side_effect=KeyError("a mistake in the code"))

    assert (await connector.sync()).status == "failed"
