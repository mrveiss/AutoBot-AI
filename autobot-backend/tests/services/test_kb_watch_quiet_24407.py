# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A watched file is read once it is quiet, as it was left on disk; only its own documents go (#24407)."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import pytest

import knowledge
import services.kb_folder_watcher as watcher_module
import services.kb_watch_ingest as ingest_module
from knowledge import fact_store
from knowledge.documents import DocumentsMixin
from knowledge.source_copies import WATCH_SOURCE
from services.kb_folder_events import KBFolderChangeHandler
from services.kb_folder_watcher import KBFolderWatcherService, WatchFolderConfig

WINDOW = 0.5


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """What reached the Knowledge Base: texts stored and file names removed."""
    record = SimpleNamespace(stored=[], removed=[])

    async def _ingest(folder_id, config, file_path, content, pages=None):
        record.stored.append(content)
        return {"status": "success"}

    async def _remove(folder_id, file_path):
        record.removed.append(file_path.name)
        return {"status": "removed", "removed": 1}

    monkeypatch.setattr(watcher_module, "BATCH_WINDOW_SECONDS", WINDOW)
    monkeypatch.setattr(watcher_module, "ingest_watched_file", _ingest)
    monkeypatch.setattr(watcher_module, "remove_watched_file", _remove)
    return record


async def _write(path: Path, text: str) -> None:
    await asyncio.to_thread(path.write_text, text, encoding="utf-8")


async def _eventually(done: Callable[[], Any], timeout: float = 10.0) -> None:
    async with asyncio.timeout(timeout):
        while not done():
            await asyncio.sleep(0.02)


def _watch(folder: Path) -> tuple[KBFolderWatcherService, KBFolderChangeHandler]:
    service = KBFolderWatcherService()
    config = WatchFolderConfig(folder_id="f1", path=str(folder), collection="docs")
    service._configs["f1"] = config
    service._stats["f1"] = {"files_ingested": 0, "last_change": None, "errors": 0, "last_error": None}
    service._loop = asyncio.get_running_loop()
    return service, KBFolderChangeHandler(service, config)


def _event(path: Path, dest: Path | None = None) -> SimpleNamespace:
    return SimpleNamespace(src_path=str(path), dest_path=str(dest) if dest else "", is_directory=False)


async def _settled(service: KBFolderWatcherService) -> None:
    await _eventually(lambda: not service._processing_tasks and not service._pending_changes.get("f1"))


@pytest.mark.asyncio
async def test_a_save_by_rename_stores_the_new_text_and_removes_nothing(tmp_path: Path, seen) -> None:
    document = tmp_path / "plan.txt"
    await _write(document, "the second version")
    service, handler = _watch(tmp_path)

    handler.on_moved(_event(document, dest=tmp_path / "plan.txt~"))
    handler.on_created(_event(document))
    await _eventually(lambda: seen.stored)
    await _settled(service)

    assert seen.stored == ["the second version"]
    assert seen.removed == []


@pytest.mark.asyncio
@pytest.mark.parametrize("reports", [["on_deleted", "on_created"], ["on_created", "on_deleted"]])
async def test_a_file_that_is_there_is_stored_whatever_the_last_event_says(tmp_path: Path, seen, reports) -> None:
    document = tmp_path / "plan.txt"
    await _write(document, "copied back")
    service, handler = _watch(tmp_path)

    for report in reports:
        getattr(handler, report)(_event(document))
    await _eventually(lambda: seen.stored)
    await _settled(service)

    assert seen.stored == ["copied back"]
    assert seen.removed == []


@pytest.mark.asyncio
async def test_a_file_written_slowly_is_read_when_it_has_gone_quiet(tmp_path: Path, seen) -> None:
    document = tmp_path / "long.txt"
    service, handler = _watch(tmp_path)
    text = ""

    for part in range(8):  # longer in all than the window, never quiet for that long
        text += f"part {part}. "
        await _write(document, text)
        handler.on_modified(_event(document))
        await asyncio.sleep(WINDOW / 5)
    await _eventually(lambda: seen.stored)
    await _settled(service)

    assert [stored.strip() for stored in seen.stored] == [text.strip()]


@pytest.mark.asyncio
async def test_a_change_that_arrives_while_another_is_processed_is_processed_too(
    tmp_path: Path, seen, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _write(tmp_path / "first.txt", "first")
    await _write(tmp_path / "second.txt", "second")
    service, _handler = _watch(tmp_path)

    async def _ingest(folder_id, config, file_path, content, pages=None):
        seen.stored.append(content)
        if content == "first":
            await service.queue_change("f1", tmp_path / "second.txt", "created")
        return {"status": "success"}

    monkeypatch.setattr(watcher_module, "ingest_watched_file", _ingest)

    await service.queue_change("f1", tmp_path / "first.txt", "created")
    await _eventually(lambda: len(seen.stored) == 2)

    assert seen.stored == ["first", "second"]


@pytest.mark.asyncio
async def test_a_due_file_written_to_again_waits_for_its_own_turn(
    tmp_path: Path, seen, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second, third = (tmp_path / f"{name}.txt" for name in ("first", "second", "third"))
    for path in (first, second, third):
        await _write(path, path.stem)
    service, _handler = _watch(tmp_path)
    removed_before_third: list[str] = []

    async def _ingest(folder_id, config, file_path, content, pages=None):
        seen.stored.append(content)
        if content == "first":  # a writer has just cut the second file, and is not done
            await _write(second, "")
            await service.queue_change("f1", second, "modified")
        elif content == "third":  # by now the second file's place in this batch has passed
            removed_before_third.extend(seen.removed)
            await _write(second, "second, whole")
            await service.queue_change("f1", second, "modified")
        return {"status": "success"}

    monkeypatch.setattr(watcher_module, "ingest_watched_file", _ingest)
    quiet = asyncio.get_running_loop().time() - WINDOW
    service._pending_changes["f1"] = {path: ("modified", quiet) for path in (first, second, third)}
    service._processing_tasks["f1"] = asyncio.create_task(service._process_pending_changes("f1"))
    await _settled(service)

    assert removed_before_third == []
    assert seen.removed == []
    assert seen.stored == ["first", "third", "second, whole"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "said"),
    [("partial", "mixes earlier and new text"), ("error", "may be partly overwritten"), ("rejected", "is kept")],
)
async def test_the_error_says_what_is_left_of_the_earlier_version(
    tmp_path: Path, seen, monkeypatch: pytest.MonkeyPatch, status: str, said: str
) -> None:
    await _write(tmp_path / "plan.txt", "new text")
    service, _handler = _watch(tmp_path)

    async def _ingest(folder_id, config, file_path, content, pages=None):
        return {"status": status}

    monkeypatch.setattr(watcher_module, "ingest_watched_file", _ingest)

    await service._process_single_change("f1", tmp_path / "plan.txt", "modified")

    assert said in service._stats["f1"]["last_error"]


@pytest.mark.asyncio
async def test_a_file_emptied_takes_its_document_with_it(tmp_path: Path, seen) -> None:
    await _write(tmp_path / "plan.txt", "   \n")
    service, _handler = _watch(tmp_path)

    await service._process_single_change("f1", tmp_path / "plan.txt", "modified")

    assert seen.stored == []
    assert seen.removed == ["plan.txt"]


@pytest.mark.asyncio
async def test_a_refused_version_keeps_the_old_document_and_says_why(
    tmp_path: Path, seen, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _write(tmp_path / "plan.txt", "far too long")
    monkeypatch.setattr("knowledge.upload_content.MAX_FILE_SIZE_BYTES", 3)
    service, _handler = _watch(tmp_path)

    await service._process_single_change("f1", tmp_path / "plan.txt", "modified")

    assert seen.stored == []
    assert seen.removed == []
    error = service._stats["f1"]["last_error"]
    assert "plan.txt" in error and "earlier version is kept" in error and "too large" in error


@pytest.mark.asyncio
async def test_page_metadata_reaches_the_stored_document(monkeypatch: pytest.MonkeyPatch) -> None:
    written: list[dict] = []

    class _KB:
        async def document_of_watched_file(self, folder_id, file_path, new_id):
            return new_id

        async def add_document(self, content, metadata, doc_id=None):
            written.append(metadata)
            return {"status": "success"}

    async def _kb() -> _KB:
        return _KB()

    async def _resolved(name):
        return {"status": "resolved", "collection_id": "c1"}

    monkeypatch.setattr(knowledge, "get_knowledge_base", _kb, raising=False)
    monkeypatch.setattr(ingest_module, "resolve_collection_id", _resolved)
    config = WatchFolderConfig(folder_id="f1", path="/watched", collection="docs")

    await ingest_module.ingest_watched_file("f1", config, Path("/watched/a.pdf"), "text", {"page_count": 3})

    assert written[0]["page_count"] == 3
    assert written[0]["file_path"] == str(Path("/watched/a.pdf"))


class _Store(DocumentsMixin):
    """The real lookups over a fact store held in memory; deleting records the id."""

    def __init__(self, facts: dict[str, dict]) -> None:
        self.facts = facts
        self.deleted: list[str] = []

    async def delete_fact(self, fact_id):
        self.deleted.append(fact_id)
        return {"status": "success"}


def _store(monkeypatch: pytest.MonkeyPatch, facts: dict[str, dict]) -> _Store:
    store = _Store(facts)

    async def _of_file(folder_id, file_path):
        wanted = (folder_id, file_path)
        return [(i, about) for i, about in facts.items() if (about.get("folder_id"), about.get("file_path")) == wanted]

    async def _of_document(doc_id, chunk_prefix):
        return [about for i, about in facts.items() if i == doc_id or i.startswith(chunk_prefix)]

    async def _kb() -> _Store:
        return store

    monkeypatch.setattr(fact_store, "facts_of_watched_file", _of_file)
    monkeypatch.setattr(fact_store, "metadata_of_document", _of_document)
    monkeypatch.setattr(knowledge, "get_knowledge_base", _kb, raising=False)
    return store


def _about(document: str, **more: Any) -> dict:
    base = {"source": WATCH_SOURCE, "folder_id": "f1", "file_path": "/watched/a.txt", "document_id": document}
    return {**base, **more}


@pytest.mark.asyncio
async def test_every_chunk_of_a_removed_file_goes(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store(monkeypatch, {f"d1_chunk_{n}": _about("d1") for n in range(40)})

    result = await ingest_module.remove_watched_file("f1", Path("/watched/a.txt"))

    assert result == {"status": "removed", "removed": 40}
    assert sorted(store.deleted) == sorted(store.facts)


@pytest.mark.asyncio
async def test_a_document_a_person_has_taken_over_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store(monkeypatch, {"d1": _about("d1", owner_id="someone"), "d2": _about("d2")})

    result = await ingest_module.remove_watched_file("f1", Path("/watched/a.txt"))

    assert result == {"status": "removed", "removed": 1}
    assert store.deleted == ["d2"]


@pytest.mark.asyncio
async def test_when_only_a_persons_document_is_left_nothing_is_deleted(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store(monkeypatch, {"d1": _about("d1", owner_id="someone")})

    result = await ingest_module.remove_watched_file("f1", Path("/watched/a.txt"))

    assert result == {"status": "kept", "removed": 0}
    assert store.deleted == []
