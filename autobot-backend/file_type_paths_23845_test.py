# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every reading path asks the file type registry: a packaged type is read, a closed one is not (#23845)."""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import file_type_registry
import knowledge.connectors.nextcloud as nextcloud_module
from autobot_shared.file_types_contract import FileType
from autobot_shared.plugin_sdk.connection_points import PointDeclaration
from autobot_shared.plugin_sdk.point_catalog import KNOWLEDGE_FILE_TYPE
from autobot_shared.ssot_config import config
from chat_workflow import attachment_context, attachment_extract
from file_type_registry import file_types
from knowledge.connectors.base import AbstractConnector
from knowledge.connectors.content_extraction import extract_typed_text
from knowledge.connectors.file_server import FileServerConnector
from knowledge.connectors.gdrive import GoogleDriveConnector
from knowledge.connectors.models import ConnectorConfig, SourceSkipped, SyncResult
from knowledge.connectors.nextcloud import NextcloudConnector
from llc.services.attachment_service import _extract_text
from media.document.extraction import DocumentExtractionError, ExtractedDocument
from services.kb_folder_events import _concerns_the_kb


def _packaged(name: str, category: str, text: str) -> FileType:
    return FileType(
        name=name,
        extensions=(f".{name}",),
        media_types=(f"application/x-{name}",),
        category=category,
        read=lambda raw, filename: ExtractedDocument(format=name, text=f"{text} {len(raw)}"),
    )


class _WithOneMore:
    """The built-in declarations plus one more package's."""

    def __init__(self, real, extra) -> None:
        self._real, self._extra = real, extra

    def declarations(self, point):
        return [*self._real.declarations(point), *(self._extra if point == KNOWLEDGE_FILE_TYPE else [])]


@pytest.fixture
def packaged_types(monkeypatch):
    """``.rtfx`` and the markup type ``.page``, declared by a package and not registered by code."""
    types = (_packaged("rtfx", "document", "rich"), _packaged("page", "markup", "raw"))
    declaration = PointDeclaration("pack", "pack:FILE_TYPES", {"rtfx": [".rtfx"], "page": [".page"]})
    monkeypatch.setattr(file_types, "_packages", _WithOneMore(file_types._packages, [(declaration, types)]))
    monkeypatch.setattr(file_types, "_entries", None)


def _connector(kind, **settings):
    return kind(ConnectorConfig(connector_id="c1", connector_type="t", name="n", config=settings))


def _drive(monkeypatch, file_name: str, mime_type: str):
    connector = _connector(GoogleDriveConnector, token="t")

    async def request(method, url, **kwargs):
        if kwargs.get("raw_content"):
            return {"status_code": 200, "content": b"bytes"}
        return {"status_code": 200, "body": {"name": file_name, "mimeType": mime_type}}

    monkeypatch.setattr(connector, "_drive_request", request)
    return connector


@pytest.mark.asyncio
async def test_a_packaged_type_is_read_through_a_connector(packaged_types, monkeypatch) -> None:
    connector = _drive(monkeypatch, "a.rtfx", "application/x-rtfx")

    result = await connector.fetch_content("gdrive:c1:file:f1")

    assert result is not None and "rich 5" in result.content


@pytest.mark.asyncio
async def test_a_packaged_type_is_read_through_a_chat_attachment(packaged_types, tmp_path) -> None:
    path = tmp_path / "a.rtfx"
    await asyncio.to_thread(path.write_bytes, b"bytes")

    text = await attachment_context._extract(None, "s", {"file_path": str(path)}, ".rtfx")

    assert text == "rich 5"


@pytest.mark.asyncio
async def test_a_chat_attachment_follows_its_type_being_turned_off_and_on(monkeypatch, tmp_path) -> None:
    """Neither the text nor the refusal of an earlier turn outlives the setting."""
    attachment_extract.clear_text_cache()
    path = tmp_path / "a.json"
    await asyncio.to_thread(path.write_text, "{}", encoding="utf-8")
    info = {"file_id": "f", "file_path": str(path), "filename": "a.json", "mime_type": "application/json"}
    manager = SimpleNamespace(get_file_content=AsyncMock(return_value={"content": "{}"}))
    enabled = config.misc.disabled_file_types

    async def answer() -> str:
        try:
            return await attachment_context._read_text(manager, "s", info)
        except attachment_context._Skip as skip:
            return skip.code

    seen = []
    for disabled in (enabled, "json", enabled):
        monkeypatch.setattr(config.misc, "disabled_file_types", disabled)
        seen.append(await answer())
    attachment_extract.clear_text_cache()

    assert seen == ["{}", "unsupported", "{}"]


def test_a_text_like_packaged_type_is_decoded_by_the_base(packaged_types) -> None:
    text = extract_typed_text(b"<p>kept</p><script>dropped()</script>", ".page")

    assert "kept" in text and "dropped" not in text and "raw" not in text


def test_nextcloud_reads_a_document_with_its_reader(packaged_types) -> None:
    connector = _connector(NextcloudConnector, nextcloud_url="https://cloud.example", username="u", password="p")

    assert connector._decode("id", b"bytes", ".rtfx") == "rich 5"
    assert connector._decode("id", b"plain", ".txt") == "plain"


@pytest.mark.parametrize("name", ["report.json", "report.md"])
def test_a_work_item_attachment_of_a_disabled_type_is_not_read(monkeypatch, tmp_path, name) -> None:
    path = tmp_path / name
    path.write_text("{}", encoding="utf-8")
    assert _extract_text(path, name) == "{}"

    monkeypatch.setattr(config.misc, "disabled_file_types", "json,text")

    assert _extract_text(path, name) is None


def test_a_deletion_reaches_the_kb_for_a_disabled_type(monkeypatch) -> None:
    monkeypatch.setattr(config.misc, "disabled_file_types", "docx")

    assert _concerns_the_kb(".docx", "deleted")
    assert not _concerns_the_kb(".docx", "modified")
    assert not _concerns_the_kb(".docx", "created")


def test_a_csv_keeps_the_media_type_its_source_gave() -> None:
    assert GoogleDriveConnector._get_content_type(".csv", "text/csv") == "text/csv"
    assert file_types.media_type_of(".ppt") is None


@pytest.mark.asyncio
async def test_a_skipped_file_is_not_failed_and_is_found_again_once_readable(monkeypatch, tmp_path) -> None:
    await asyncio.to_thread((tmp_path / "a.json").write_text, '{"k": 1}', encoding="utf-8")
    connector = _connector(FileServerConnector, base_path=str(tmp_path))
    stored: dict[str, str] = {}

    async def store(source_id, value):
        stored[source_id] = value

    async def load(source_id):
        return stored.get(source_id)

    monkeypatch.setattr(connector, "_write_ts", store)
    monkeypatch.setattr(connector, "_load_ts", load)
    monkeypatch.setattr(config.misc, "disabled_file_types", "json")
    result = SyncResult(connector_id="c1", started_at=datetime.now(timezone.utc), completed_at=None, status="")
    [change] = await connector.detect_changes()

    await connector._process_change(change, result)

    assert (result.sources_left_out, result.read_again, result.sources_failed, result.errors) == (
        1,
        [change.source_id],
        0,
        [],
    )
    monkeypatch.setattr(config.misc, "disabled_file_types", "")
    later = datetime.now(timezone.utc)
    assert [c.source_id for c in await connector.detect_changes(since=later)] == [change.source_id]


@pytest.mark.asyncio
async def test_a_skipped_file_is_not_marked_as_done(monkeypatch, tmp_path) -> None:
    for name in ("a.json", "b.txt"):
        await asyncio.to_thread((tmp_path / name).write_text, "1", encoding="utf-8")
    connector = _connector(FileServerConnector, base_path=str(tmp_path))
    done: list[str] = []

    async def checkpoint(source_id, version=""):
        done.append(source_id)

    async def nothing(*args, **kwargs):
        return None

    monkeypatch.setattr(connector, "_write_checkpoint", checkpoint)
    for name in ("_write_ts", "_write_progress", "_ingest_content"):
        monkeypatch.setattr(connector, name, nothing)
    monkeypatch.setattr(config.misc, "disabled_file_types", "json")
    result = SyncResult(connector_id="c1", started_at=datetime.now(timezone.utc), completed_at=None, status="")
    changes = await connector.detect_changes()

    await connector._process_pending(changes, result, "job", result.started_at)

    assert len(changes) == 2 and len(result.read_again) == 1
    assert done == [c.source_id for c in changes if c.source_id not in result.read_again]


@pytest.mark.asyncio
async def test_the_drive_skips_a_disabled_type_without_failing_it(monkeypatch) -> None:
    monkeypatch.setattr(config.misc, "disabled_file_types", "docx")
    connector = _drive(monkeypatch, "a.docx", "")
    result = SyncResult(connector_id="c1", started_at=datetime.now(timezone.utc), completed_at=None, status="")

    class _Change:
        change_type, source_id = "added", "gdrive:c1:file:f1"

    await connector._process_change(_Change(), result)

    assert (result.sources_left_out, result.read_again, result.sources_failed, result.errors) == (
        1,
        [_Change.source_id],
        0,
        [],
    )


@pytest.mark.asyncio
async def test_a_reading_path_asks_about_plugins_changed_elsewhere(monkeypatch, tmp_path) -> None:
    asked = []

    async def refresh():
        asked.append(True)

    monkeypatch.setattr(file_type_registry, "refresh_plugin_activity", refresh)
    await asyncio.to_thread((tmp_path / "a.txt").write_text, "x", encoding="utf-8")

    await _connector(FileServerConnector, base_path=str(tmp_path)).detect_changes()

    assert asked


class _Download:
    """A WebDAV answer whose body takes long enough for the type to be closed."""

    status, headers = 200, {}

    def __init__(self, during) -> None:
        self._during = during

    async def read(self) -> bytes:
        self._during()
        return b"bytes"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc) -> None:
        return None


@pytest.mark.asyncio
async def test_a_type_closed_during_the_download_is_skipped(monkeypatch) -> None:
    connector = _connector(NextcloudConnector, nextcloud_url="https://cloud.example", username="u", password="p")

    class _Client:
        def tracked_request(self, *args, **kwargs):
            return _Download(lambda: monkeypatch.setattr(config.misc, "disabled_file_types", "docx"))

    monkeypatch.setattr(nextcloud_module, "get_http_client", _Client)

    with pytest.raises(SourceSkipped):
        await connector.fetch_content("nextcloud:c1:file:a.docx")


def _reading(monkeypatch, read) -> None:
    """``.rtfx``, read by *read*."""
    file_type = FileType(
        name="rtfx",
        extensions=(".rtfx",),
        media_types=("application/x-rtfx",),
        category="document",
        read=read,
    )
    declaration = PointDeclaration("pack", "pack:FILE_TYPES", {"rtfx": [".rtfx"]})
    monkeypatch.setattr(file_types, "_packages", _WithOneMore(file_types._packages, [(declaration, (file_type,))]))
    monkeypatch.setattr(file_types, "_entries", None)


def _fails(raw, filename):
    raise DocumentExtractionError("unreadable")


@pytest.mark.parametrize(
    ("read", "expected"),
    [(lambda raw, filename: ExtractedDocument(format="rtfx", text=""), ""), (_fails, None)],
    ids=["empty", "failed"],
)
@pytest.mark.asyncio
async def test_an_empty_file_is_not_a_failed_one(monkeypatch, read, expected) -> None:
    _reading(monkeypatch, read)
    nextcloud = _connector(NextcloudConnector, nextcloud_url="https://cloud.example", username="u", password="p")
    drive = _drive(monkeypatch, "a.rtfx", "application/x-rtfx")

    result = await drive.fetch_content("gdrive:c1:file:f1")

    assert nextcloud._decode("id", b"bytes", ".rtfx") == expected
    assert (None if result is None else result.content) == expected


@pytest.mark.asyncio
async def test_a_file_whose_ingest_failed_is_still_found_again(monkeypatch, tmp_path) -> None:
    await asyncio.to_thread((tmp_path / "a.txt").write_text, "x", encoding="utf-8")
    connector = _connector(FileServerConnector, base_path=str(tmp_path))
    stored: dict[str, str] = {}

    async def store(source_id, value):
        stored[source_id] = value

    async def refuse(self, content):
        raise RuntimeError("store failed")

    monkeypatch.setattr(connector, "_write_ts", store)
    monkeypatch.setattr(AbstractConnector, "_ingest_content", refuse)
    [change] = await connector.detect_changes()
    stored[change.source_id] = "skipped:file-type"
    result = SyncResult(connector_id="c1", started_at=datetime.now(timezone.utc), completed_at=None, status="")

    await connector._process_change(change, result)

    assert (result.sources_failed, stored[change.source_id]) == (1, "skipped:file-type")
