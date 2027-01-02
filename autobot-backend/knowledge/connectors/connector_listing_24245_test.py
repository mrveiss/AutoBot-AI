# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24245: a listing that was not read to its end makes the run no success, and ``last_sync_at`` stays."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fakeredis.aioredis import FakeRedis

from api._connector_sync_result import record_last_sync
from knowledge.connectors.confluence import ConfluenceConnector
from knowledge.connectors.database import DatabaseConnector
from knowledge.connectors.gdrive import GoogleDriveConnector
from knowledge.connectors.gitlab import GiteaConnector, GitLabConnector
from knowledge.connectors.jira import JiraConnector
from knowledge.connectors.models import ConnectorConfig
from knowledge.connectors.nextcloud import NextcloudConnector
from knowledge.connectors.notion import NotionConnector
from knowledge.connectors.onedrive import OneDriveConnector
from knowledge.connectors.slack import SlackConnector

SINCE = datetime(2026, 1, 1, tzinfo=timezone.utc)
_REFUSED = {"status_code": 403, "body": {}}


@pytest.fixture(autouse=True)
def redis(monkeypatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr("autobot_shared.redis_client.get_async_redis_client", AsyncMock(return_value=fake))
    return fake


def _config(**config) -> ConnectorConfig:
    return ConnectorConfig(connector_id="c1", connector_type="t", name="t", config=config, last_sync_at=SINCE)


def _answering(connector, name: str, *answers):
    setattr(connector, name, AsyncMock(side_effect=list(answers) if len(answers) > 1 else None))
    if len(answers) == 1:
        getattr(connector, name).return_value = answers[0]
    return connector


def _database() -> DatabaseConnector:
    made = DatabaseConnector(_config(query="SELECT 1"))
    made._execute_query = AsyncMock(side_effect=RuntimeError("refused"))
    return made


_REFUSED_LISTINGS = {
    "slack": lambda: _answering(
        SlackConnector(_config(channel_ids=["C1"])), "_slack_post", {"status_code": 200, "body": {"ok": False}}
    ),
    "jira": lambda: _answering(JiraConnector(_config(project_keys=["P"])), "_post", _REFUSED),
    "gitlab": lambda: _answering(GitLabConnector(_config(project_ids=["7"])), "_gl_get", _REFUSED),
    "gitlab-projects": lambda: _answering(GitLabConnector(_config()), "_gl_get", _REFUSED),
    "gitea": lambda: _answering(GiteaConnector(_config(repos=["o/r"])), "_gitea_get", _REFUSED),
    "database": _database,
    "confluence": lambda: _answering(ConfluenceConnector(_config(space_keys=["S"])), "_get", _REFUSED),
    "notion": lambda: _answering(NotionConnector(_config(database_ids=["d"])), "_notion_request", _REFUSED),
    "gdrive": lambda: _answering(GoogleDriveConnector(_config()), "_drive_request", _REFUSED),
    "onedrive": lambda: _answering(OneDriveConnector(_config()), "_graph_request", _REFUSED),
}


async def _assert_not_a_success(connector) -> None:
    result = await connector.sync()

    assert result.status in ("partial", "failed")
    assert any("not read to its end" in error for error in result.errors)
    records = MagicMock(exists=MagicMock(return_value=True))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("api._connector_sync_result.get_redis_client", lambda **_: records)
        await record_last_sync(connector, "connector:c1", result)
    assert connector.config.last_sync_at == SINCE
    records.pipeline.assert_not_called()


@pytest.mark.parametrize("name", _REFUSED_LISTINGS)
async def test_a_refused_listing_is_no_success(name) -> None:
    await _assert_not_a_success(_REFUSED_LISTINGS[name]())


async def test_a_nextcloud_folder_that_cannot_be_listed_is_no_success(monkeypatch) -> None:
    @asynccontextmanager
    async def _request(*_, **__):
        yield SimpleNamespace(status=403)

    client = SimpleNamespace(tracked_request=_request)
    monkeypatch.setattr("knowledge.connectors.nextcloud.get_http_client", lambda: client)
    config = _config(nextcloud_url="https://cloud.example.com", username="u", password="x" * 12)

    await _assert_not_a_success(NextcloudConnector(config))


async def test_what_was_listed_before_the_page_that_failed_is_taken_in(monkeypatch) -> None:
    store = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr("knowledge.get_knowledge_base", AsyncMock(return_value=MagicMock(store_fact=store)))
    issue = {"iid": 1, "updated_at": "2026-02-01", "title": "t", "description": None}
    connector = GitLabConnector(_config(project_ids=["7"], sync_merge_requests=False, per_page=1))
    _answering(
        connector,
        "_gl_get",
        {"status_code": 200, "body": {"id": 7}},  # the project's record
        {"status_code": 200, "body": [issue]},
        _REFUSED,
        {"status_code": 200, "body": issue},
    )

    result = await connector.sync()

    assert (result.status, result.added) == ("partial", 1)
    store.assert_awaited_once()


async def test_a_run_with_a_complete_listing_stays_a_success() -> None:
    nothing_new = {"status_code": 200, "body": {"issues": []}}
    connector = _answering(JiraConnector(_config(project_keys=["P"])), "_post", nothing_new)

    assert (await connector.sync()).status == "success"


async def test_a_gitea_tree_that_says_there_is_more_is_read_on() -> None:
    connector = GiteaConnector(_config(repos=["o/r"]))
    first = {"tree": [{"type": "blob", "path": "a.md", "sha": "1"}], "truncated": True}
    second = {"tree": [{"type": "blob", "path": "b.md", "sha": "2"}], "truncated": False}
    _answering(connector, "_gitea_get", {"status_code": 200, "body": first}, {"status_code": 200, "body": second})

    changes = await connector._changed_files("o", "r", None)

    assert [change.version for change in changes] == ["1", "2"]


def _block(text: str) -> dict:
    return {"type": "paragraph", "paragraph": {"rich_text": [{"plain_text": text}]}}


@pytest.mark.parametrize("second_status, text", [(200, "first\nsecond"), (403, None)], ids=["read", "refused"])
async def test_a_notion_page_with_more_blocks_than_one_answer_is_read_to_the_end(second_status, text) -> None:
    first = {"results": [_block("first")], "has_more": True, "next_cursor": "n2"}
    connector = NotionConnector(_config())
    _answering(
        connector,
        "_notion_request",
        {"status_code": 200, "body": {"last_edited_time": "v1", "properties": {}}},
        {"status_code": 200, "body": first},
        {"status_code": second_status, "body": {"results": [_block("second")]}},
    )

    content = await connector.fetch_content("p1")

    assert (content.content if content else None) == text
    assert connector._notion_request.await_args.args[1].endswith("start_cursor=n2")


def _reply(ts: str, text: str, cursor: str = "") -> dict:
    body = {"ok": True, "messages": [{"ts": ts, "text": text}], "response_metadata": {"next_cursor": cursor}}
    return {"status_code": 200, "body": body}


async def test_a_slack_thread_with_more_replies_than_one_page_is_read_to_the_end() -> None:
    connector = SlackConnector(_config(channel_ids=["C1"]))
    connector._history = AsyncMock(return_value=[{"ts": "1", "thread_ts": "1", "reply_count": 2, "text": "q"}])
    _answering(connector, "_slack_post", _reply("2", "one", "n2"), _reply("3", "two"))

    content = await connector.fetch_content("slack:c1:channel:C1:ts:1")

    assert "one" in content.content and "two" in content.content
    assert content.metadata["thread_reply_count"] == 2
    assert connector._slack_post.await_args.args[1]["cursor"] == "n2"


async def test_an_incremental_jira_query_without_project_keys_is_valid(monkeypatch) -> None:
    monkeypatch.setattr("knowledge.connectors.jira.now_utc", lambda: datetime(2026, 1, 1, 1, 30, tzinfo=timezone.utc))
    connector = _answering(JiraConnector(_config()), "_post", {"status_code": 200, "body": {"issues": []}})

    await connector.detect_changes(SINCE)

    assert connector._post.await_args.args[1]["jql"] == 'updated >= "-91m" order by updated desc'
    assert connector._build_jql() == 'updated >= "1970-01-01" order by updated desc'  # a restriction (#24333)


_OFF = {"id": 7, "issues_access_level": "disabled", "merge_requests_enabled": False, "empty_repo": True}
_GITEA_OFF = {"id": 7, "has_issues": False, "has_pull_requests": False, "empty": True}


@pytest.mark.parametrize(
    "made, get, record",
    [
        (lambda: GitLabConnector(_config(project_ids=["7"], sync_files=True)), "_gl_get", _OFF),
        (lambda: GiteaConnector(_config(repos=["o/r"], sync_files=True)), "_gitea_get", _GITEA_OFF),
    ],
    ids=["gitlab", "gitea"],
)
async def test_what_a_project_says_is_off_or_empty_is_not_asked_for(made, get, record) -> None:
    connector = _answering(made(), get, {"status_code": 200, "body": record}, _REFUSED, _REFUSED, _REFUSED)

    assert (await connector.sync()).status == "success"
    getattr(connector, get).assert_awaited_once()


async def test_a_listed_project_with_issues_off_is_asked_only_for_the_rest() -> None:
    connector = GitLabConnector(_config())
    project = {"id": 7, "issues_enabled": False}
    _answering(
        connector,
        "_gl_get",
        {"status_code": 200, "body": [project]},
        {"status_code": 200, "body": []},
        {"status_code": 200, "body": []},
    )

    assert (await connector.sync()).status == "success"
    asked = [call.args[0] for call in connector._gl_get.await_args_list]
    assert [path for path in asked if "/issues" in path] == []
    assert any("/merge_requests" in path for path in asked)


async def test_a_page_shorter_than_asked_for_is_not_taken_for_the_end() -> None:
    connector = GiteaConnector(_config(repos=["o/r"], per_page=50))
    pages = [{"status_code": 200, "body": body} for body in ([{"number": 1}], [{"number": 2}], [])]
    _answering(connector, "_gitea_get", *pages)

    assert [item["number"] for item in await connector._paginate("/repos/o/r/issues")] == [1, 2]


async def test_a_truncated_tree_page_with_nothing_in_it_is_a_gap() -> None:
    connector = GiteaConnector(_config(repos=["o/r"], sync_issues=False, sync_merge_requests=False, sync_files=True))
    record = {"status_code": 200, "body": {"id": 7}}
    _answering(connector, "_gitea_get", record, {"status_code": 200, "body": {"tree": [], "truncated": True}})

    await _assert_not_a_success(connector)


async def test_a_rate_limited_blocks_request_is_tried_again(monkeypatch) -> None:
    connector = NotionConnector(_config())
    monkeypatch.setattr(connector, "backoff_time", lambda _: 0)
    answers = [{"status_code": 429, "body": {}}, {"status_code": 200, "body": {"results": [_block("first")]}}]
    _answering(connector, "_notion_request", *answers)

    assert await connector._read_blocks("p1") == [_block("first")]


async def test_jira_page_tokens_that_go_round_end_the_listing_as_a_gap() -> None:
    connector = JiraConnector(_config(project_keys=["P"]))
    pages = [{"status_code": 200, "body": {"issues": [], "nextPageToken": token}} for token in ("A", "B", "A")]
    _answering(connector, "_post", *pages)

    await _assert_not_a_success(connector)

    assert connector._post.await_count == 3


@pytest.mark.parametrize(
    "record, listed",
    [
        ({"repository_access_level": "disabled"}, False),
        ({"repository_access_level": "private"}, True),
        ({"visibility": "private", "permissions": {"project_access": {"access_level": 10}}}, True),
    ],
)
async def test_only_a_repository_that_is_switched_off_is_not_asked_for(record, listed) -> None:
    connector = GitLabConnector(_config(project_ids=["7"], sync_issues=False, sync_files=True))
    _answering(
        connector, "_gl_get", {"status_code": 200, "body": {"id": 7, **record}}, *[{"status_code": 200, "body": []}] * 2
    )

    assert (await connector.sync()).status == "success"
    assert connector._gl_get.await_count == (3 if listed else 1)


@pytest.mark.parametrize(
    "made, get, name",
    [
        (lambda: GitLabConnector(_config(project_ids=["7"])), "_gl_get", "updated_after"),
        (lambda: GiteaConnector(_config(repos=["o/r"], sync_merge_requests=False)), "_gitea_get", "since"),
    ],
    ids=["gitlab", "gitea"],
)
async def test_the_time_in_the_address_keeps_its_offset(made, get, name) -> None:
    connector = _answering(made(), get, {"status_code": 200, "body": []})

    await connector.detect_changes(SINCE)

    paths = [call.args[0] for call in getattr(connector, get).await_args_list]
    assert any(f"{name}=2026-01-01T00%3A00%3A00%2B00%3A00" in path for path in paths)
    assert not any("+" in path for path in paths)
