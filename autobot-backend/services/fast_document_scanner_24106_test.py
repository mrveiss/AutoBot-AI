# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The changed-man-page scan offers a page until it is in the knowledge base (#24106)."""

from __future__ import annotations

import asyncio
import json
import os
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from knowledge.ingest_sanitize import sanitize_fact_content
from services import fast_document_scanner
from services import man_page_ingestion as ingest
from services import man_page_store
from services.fast_document_scanner import FastDocumentScanner


class _Kb:
    """The knowledge base as the ingestion path sees it: a known ``unique_key`` is ``duplicate`` whatever the text."""

    def __init__(self):
        self.texts: dict = {}
        self.writes: list = []
        self.refused: set = set()  # sections whose storage fails
        self.update_fails = False
        self.metadata: dict = {}
        self.cancel_vectors = False

    async def store_fact(self, content, metadata):
        key = metadata["unique_key"]
        if metadata["section"] in self.refused:
            return {"status": "error"}
        if key in self.texts:
            return {"status": "duplicate", "fact_id": key}
        self.texts[key] = sanitize_fact_content(content, dict(metadata))[0]
        self.metadata[key] = dict(metadata)
        self.writes.append(key)
        return {"status": "success", "fact_id": key}

    async def _read_fact_for_write(self, fact_id):
        metadata = dict(self.metadata[fact_id])
        return {"content": self.texts[fact_id], "metadata": json.dumps(metadata)}, metadata

    async def update_fact(self, fact_id, content=None, metadata=None, *, touch=True):
        if self.update_fails:
            return {"status": "error", "message": "Knowledge operation failed"}
        self.metadata[fact_id].update(metadata or {})
        if touch:  # as the real one
            self.metadata[fact_id]["updated_at"] = "2027-01-01T00:00:00+00:00"
        if content is not None:  # text and metadata are written before the vectors, as the real one
            self.texts[fact_id] = sanitize_fact_content(content, {})[0]
            self.writes.append(fact_id)
            if self.cancel_vectors:
                raise asyncio.CancelledError
        return {"status": "success", "fact_id": fact_id}

    def text_of(self, section: str) -> str:
        (text,) = [text for key, text in self.texts.items() if key.endswith(f":{section}")]
        return text


class _Redis:
    """The scanner's Redis: hashes and sets."""

    def __init__(self):
        self.hashes: dict = {}
        self.sets: dict = {}

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    def hset(self, key, mapping):
        self.hashes[key] = dict(mapping)

    def smembers(self, key):
        return set(self.sets.get(key, set()))

    def sadd(self, key, *members):
        self.sets.setdefault(key, set()).update(members)

    def delete(self, key):
        self.sets.pop(key, None)

    def expire(self, key, ttl):
        pass


@pytest.fixture(autouse=True)
def _no_row_table(monkeypatch):
    """The stand-ins below answer from their Redis copy; ``man_page_overtaken_write_test.py`` has the rows."""
    monkeypatch.setattr("knowledge.fact_store.load_fact", AsyncMock(return_value=None))


@pytest.fixture
def pages(tmp_path):
    """printf(1) and printf(3), as files on disk."""
    made = []
    for section in ("1", "3"):
        directory = tmp_path / f"man{section}"
        directory.mkdir()
        page = directory / f"printf.{section}"
        page.write_text("NAME printf", encoding="utf-8")
        made.append(page)
    return made


def _scanner(monkeypatch, pages) -> FastDocumentScanner:
    scanner = FastDocumentScanner(_Redis())
    monkeypatch.setattr(scanner, "_get_man_page_paths", lambda: {"printf": [str(page) for page in pages]})
    return scanner


def _offered(scan: dict) -> list:
    changes = scan["changes"]
    return sorted(entry["file_path"] for entry in changes["added"] + changes["updated"])


def _changes_route(monkeypatch, scanner, kb, pages):
    """POST /scan_man_pages_changes with the real scanner and ingestion; ``man`` and the stores stand in."""
    from api import knowledge_population as pop

    context = {key: "x" for key in ("machine_id", "machine_ip", "os_name", "os_version", "os_type")}
    context.update(architecture="x", kernel_version="x")
    by_section = {page.suffix[1:]: page for page in pages}

    async def man(_command, section):
        return await asyncio.to_thread(by_section[section].read_text, encoding="utf-8")

    monkeypatch.setattr(pop, "get_or_create_knowledge_base", AsyncMock(return_value=kb))
    monkeypatch.setattr("services.fast_document_scanner.FastDocumentScanner", lambda _redis: scanner)
    monkeypatch.setattr("autobot_shared.redis_client.get_redis_client", MagicMock())
    monkeypatch.setattr("utils.system_context.get_system_context", lambda: context)
    monkeypatch.setattr(ingest, "_get_man_content", man)
    monkeypatch.setattr(ingest, "_get_man_page_description", AsyncMock(return_value="print"))
    monkeypatch.setattr(ingest, "host_node_id", AsyncMock(return_value=None))

    def call():
        return asyncio.run(pop.scan_man_pages_changes(request={}, req=MagicMock(), background_tasks=MagicMock()))

    return call


def test_a_page_whose_storage_failed_is_offered_again(monkeypatch, pages):
    scanner, kb = _scanner(monkeypatch, pages), _Kb()
    kb.refused = {"3"}

    _changes_route(monkeypatch, scanner, kb, pages)()

    assert _offered(scanner.scan_for_changes(machine_id="host")) == [str(pages[1])]


@pytest.mark.parametrize("already_held", [False, True])
def test_a_stored_or_already_held_page_is_not_offered_again(monkeypatch, pages, already_held):
    kb = _Kb()
    if already_held:  # another scanner state (an expired entry) stored them before
        _changes_route(monkeypatch, _scanner(monkeypatch, pages), kb, pages)()
        kb.writes.clear()
    scanner = _scanner(monkeypatch, pages)
    for _report_only in range(2):  # a scan nothing stored from saves nothing
        assert _offered(scanner.scan_for_changes(machine_id="host")) == [str(page) for page in pages]

    _changes_route(monkeypatch, scanner, kb, pages)()
    again = scanner.scan_for_changes(machine_id="host")

    assert _offered(again) == []
    assert again["summary"]["unchanged"] == 1
    assert len(kb.writes) == (0 if already_held else 2)


def test_a_changed_pages_new_text_reaches_the_knowledge_base(monkeypatch, pages):
    scanner, kb = _scanner(monkeypatch, pages), _Kb()
    scan = _changes_route(monkeypatch, scanner, kb, pages)
    scan()
    kb.writes.clear()
    pages[1].write_text("NAME printf, second edition", encoding="utf-8")
    pages[0].write_text("NAME printf", encoding="utf-8")
    os.utime(pages[0], (1, 1))  # touched, same text

    result = scan()

    assert "second edition" in kb.text_of("3")
    assert len(kb.writes) == 1
    assert result["items_stored"] == 1
    assert _offered(scanner.scan_for_changes(machine_id="host")) == []


def test_a_failed_update_is_tried_again(monkeypatch, pages):
    scanner, kb = _scanner(monkeypatch, pages), _Kb()
    scan = _changes_route(monkeypatch, scanner, kb, pages)
    scan()
    pages[1].write_text("NAME printf, second edition", encoding="utf-8")
    kb.update_fails = True

    with pytest.raises(HTTPException) as failed:  # the store refused every page of this run: the run fails
        scan()
    assert failed.value.status_code == 500
    assert "second edition" not in kb.text_of("3")
    kb.update_fails = False
    kb.writes.clear()
    scan()

    assert len(kb.writes) == 1
    assert "second edition" in kb.text_of("3")


@pytest.mark.parametrize("recorded", [True, False], ids=["ingested", "stored-before-digests"])
def test_a_persons_edit_is_kept_when_the_page_changes(monkeypatch, pages, recorded):
    scanner, kb = _scanner(monkeypatch, pages), _Kb()
    scan = _changes_route(monkeypatch, scanner, kb, pages)
    scan()
    (key,) = [key for key in kb.texts if key.endswith(":3")]
    if not recorded:
        del kb.metadata[key][man_page_store.TEXT_DIGEST]
    asyncio.run(kb.update_fact(key, content="my own note"))  # a person's edit
    pages[1].write_text("NAME printf, second edition", encoding="utf-8")
    said = MagicMock()
    monkeypatch.setattr(man_page_store.logger, "info", said)

    result = scan()

    assert kb.text_of("3") == "my own note"
    assert (result["items_stored"], result["items_failed"]) == (0, 0)
    assert any("keeps its text" in call.args[0] for call in said.call_args_list)
    assert _offered(scanner.scan_for_changes(machine_id="host")) == []


def test_a_page_stored_before_digests_and_never_updated_takes_the_new_text(monkeypatch, pages):
    scanner, kb = _scanner(monkeypatch, pages), _Kb()
    scan = _changes_route(monkeypatch, scanner, kb, pages)
    scan()
    for metadata in kb.metadata.values():
        del metadata[man_page_store.TEXT_DIGEST]
    pages[1].write_text("NAME printf, second edition", encoding="utf-8")

    result = scan()

    assert "second edition" in kb.text_of("3")
    assert result["items_stored"] == 1


def test_an_unchanged_page_stored_before_digests_takes_a_later_change(monkeypatch, pages):
    scanner, kb = _scanner(monkeypatch, pages), _Kb()
    scan = _changes_route(monkeypatch, scanner, kb, pages)
    scan()
    for metadata in kb.metadata.values():
        del metadata[man_page_store.TEXT_DIGEST]
    os.utime(pages[1], (1, 1))  # offered again, same text
    scan()
    pages[1].write_text("NAME printf, second edition", encoding="utf-8")
    scan()

    assert "second edition" in kb.text_of("3")


def test_a_cancel_before_the_vectors_is_written_again_by_the_next_scan(monkeypatch, pages):
    scanner, kb = _scanner(monkeypatch, pages), _Kb()
    scan = _changes_route(monkeypatch, scanner, kb, pages)
    scan()
    pages[1].write_text("NAME printf, second edition", encoding="utf-8")
    kb.cancel_vectors = True
    with pytest.raises(asyncio.CancelledError):
        scan()
    kb.cancel_vectors = False
    kb.writes.clear()

    scan()

    assert len(kb.writes) == 1  # the same text again, for its vectors
    os.utime(pages[1], (1, 1))
    scan()
    assert len(kb.writes) == 1  # finished: nothing is done again


def test_a_change_in_any_sections_page_is_seen_without_reading_files(monkeypatch, pages):
    scanner = _scanner(monkeypatch, pages)
    first = scanner.scan_for_changes(machine_id="host")
    scanner.record_stored(first["changes"]["added"])
    assert sorted(entry["document_id"] for entry in first["changes"]["added"]) == ["man-printf.1", "man-printf.3"]

    pages[1].write_text("NAME printf, changed", encoding="utf-8")
    reading = MagicMock(side_effect=AssertionError("the scan read a file"))
    monkeypatch.setattr(fast_document_scanner, "open", reading, raising=False)
    monkeypatch.setattr(fast_document_scanner.gzip, "open", reading)

    assert _offered(scanner.scan_for_changes(machine_id="host")) == [str(pages[1])]


@pytest.mark.asyncio
async def test_the_scan_task_records_only_what_was_stored(monkeypatch, pages):
    from tasks import knowledge_tasks

    scanner = _scanner(monkeypatch, pages)
    scan = scanner.scan_for_changes(machine_id="host")
    parsed = [{**entry, "content": entry["file_path"]} for entry in scan["changes"]["added"]]

    async def store_fact(content, metadata):
        return {"status": "success", "fact_id": "f"} if content == str(pages[0]) else {"status": "error"}

    held = {"content": sanitize_fact_content(str(pages[0]), {})[0], "metadata": "{}"}
    kb = SimpleNamespace(
        store_fact=store_fact,
        _read_fact_for_write=AsyncMock(return_value=(held, {})),
        update_fact=AsyncMock(return_value={"status": "success"}),
    )

    counts = await knowledge_tasks._store_scan_results_to_kb(kb, {"parsed_content": parsed}, scanner)

    assert counts == man_page_store.BatchOutcome(indexed=1, storage_failed=1)
    assert _offered(scanner.scan_for_changes(machine_id="host")) == [str(pages[1])]


@pytest.mark.asyncio
async def test_the_host_scan_records_only_what_was_vectorized(monkeypatch, pages):
    from api import knowledge_maintenance

    scanner = _scanner(monkeypatch, pages)
    monkeypatch.setattr(scanner, "read_man_page_content", lambda path, _command: f"NAME printf in {path}")
    scan = scanner.scan_for_changes(machine_id="host")

    async def add_document(content, metadata, doc_id):
        return {"status": "duplicate" if doc_id == "man-printf.1" else "error"}

    kb = SimpleNamespace(
        add_document=add_document,
        _read_fact_for_write=AsyncMock(return_value=None),
        stored_chunk_count=AsyncMock(return_value=0),
        redis_client=_Redis(),
    )
    await knowledge_maintenance._process_vectorization(kb, scanner, scan, "host")

    assert _offered(scanner.scan_for_changes(machine_id="host")) == [str(pages[1])]


def test_the_scan_task_offers_a_page_without_text_again_only_when_it_changes(monkeypatch, tmp_path):
    page = tmp_path / "blank.1"
    page.write_text("", encoding="utf-8")
    scanner = _scanner(monkeypatch, [page])
    # The man directories and the ``man`` binary are the machine's; tmp_path stands in for them.
    monkeypatch.setattr("autobot_shared.security.path_validator.validate_path", lambda path, **_kw: path)
    no_manual = MagicMock(return_value=SimpleNamespace(returncode=1, stdout="", stderr="no entry"))
    monkeypatch.setattr("services.man_page_parser.ManPageParser._run_man_subprocess", no_manual)
    said = MagicMock()
    monkeypatch.setattr(fast_document_scanner.logger, "info", said)

    assert scanner.scan_and_parse_changes(machine_id="host")["parsed_content"] == []
    assert _offered(scanner.scan_and_parse_changes(machine_id="host")) == []
    assert sum(call.args[0].startswith("No text in") for call in said.call_args_list) == 1

    page.write_text("changed", encoding="utf-8")
    assert _offered(scanner.scan_for_changes(machine_id="host")) == [str(page)]


def test_the_scan_task_offers_a_page_it_could_not_read_again(monkeypatch, tmp_path):
    page = tmp_path / "broken.1.gz"
    page.write_text("not gzip", encoding="utf-8")
    scanner = _scanner(monkeypatch, [page])
    monkeypatch.setattr("autobot_shared.security.path_validator.validate_path", lambda path, **_kw: path)
    failed = MagicMock(return_value=SimpleNamespace(returncode=1, stdout="", stderr="failed"))
    monkeypatch.setattr("services.man_page_parser.ManPageParser._run_man_subprocess", failed)

    assert scanner.scan_and_parse_changes(machine_id="host")["parsed_content"] == []

    assert _offered(scanner.scan_for_changes(machine_id="host")) == [str(page)]


@pytest.mark.parametrize("answer,offered_again", [("", 0), (None, 2)], ids=["no-manual", "timeout"])
def test_the_changes_route_records_a_page_with_no_manual_and_retries_a_timeout(
    monkeypatch, pages, answer, offered_again
):
    scanner, kb = _scanner(monkeypatch, pages), _Kb()
    scan = _changes_route(monkeypatch, scanner, kb, pages)
    monkeypatch.setattr(ingest, "_get_man_content", AsyncMock(return_value=answer))

    scan()

    assert len(_offered(scanner.scan_for_changes(machine_id="host"))) == offered_again
    assert kb.writes == []


@pytest.mark.asyncio
async def test_a_man_call_that_times_out_is_not_an_empty_manual(monkeypatch):
    monkeypatch.setattr(ingest.asyncio, "create_subprocess_exec", AsyncMock())
    monkeypatch.setattr(ingest, "_communicate", AsyncMock(side_effect=asyncio.TimeoutError))

    assert await ingest._get_man_content("printf", "1") is None


@pytest.mark.asyncio
async def test_the_host_scan_records_a_page_without_text(monkeypatch, pages):
    from api import knowledge_maintenance

    scanner = _scanner(monkeypatch, pages)
    monkeypatch.setattr(scanner, "read_man_page_content", lambda _path, _command: "")
    scan = scanner.scan_for_changes(machine_id="host")

    await knowledge_maintenance._process_vectorization(SimpleNamespace(), scanner, scan, "host")

    assert _offered(scanner.scan_for_changes(machine_id="host")) == []


@pytest.mark.parametrize("code,content", [(ingest.MAN_NOT_FOUND_EXIT, ""), (2, None)], ids=["no-page", "man-error"])
@pytest.mark.asyncio
async def test_only_a_missing_page_is_an_empty_manual(monkeypatch, code, content):
    monkeypatch.setattr(ingest.asyncio, "create_subprocess_exec", AsyncMock(return_value=MagicMock(returncode=code)))
    monkeypatch.setattr(ingest, "_communicate", AsyncMock(return_value=(b"", b"")))

    assert await ingest._get_man_content("printf", "1") == content


@pytest.mark.asyncio
async def test_the_host_scan_retries_a_failed_read_made_off_the_loop(monkeypatch, pages):
    from api import knowledge_maintenance

    scanner = _scanner(monkeypatch, pages)
    loop_thread, off_loop = threading.get_ident(), []

    def failed_read(_path, _command):
        off_loop.append(threading.get_ident() != loop_thread)

    monkeypatch.setattr(scanner, "read_man_page_content", failed_read)
    scan = scanner.scan_for_changes(machine_id="host")

    await knowledge_maintenance._process_vectorization(SimpleNamespace(), scanner, scan, "host")

    assert off_loop == [True, True]
    assert len(_offered(scanner.scan_for_changes(machine_id="host"))) == 2


class _DocKb:
    """``add_document`` under a document id: each chunk is a fact, and a new version replaces it."""

    def __init__(self):
        self.facts: dict = {}
        self.redis_client = _Redis()

    async def stored_chunk_count(self, doc_id):
        return len([fact_id for fact_id in self.facts if fact_id.startswith(doc_id)])

    async def _read_fact_for_write(self, fact_id):
        fact = self.facts.get(fact_id)
        if fact is None:
            return None
        return {"content": fact["content"], "metadata": json.dumps(fact["metadata"])}, dict(fact["metadata"])

    async def add_document(self, content, metadata, doc_id):
        self.facts = {
            man_page_store.chunk_fact_id(doc_id, index): {"content": text, "metadata": dict(metadata)}
            for index, text in enumerate(man_page_store.chunk_texts(content))
        }
        return {"status": "success", "fact_id": doc_id}

    async def update_fact(self, fact_id, content=None, metadata=None, *, touch=True):
        self.facts[fact_id]["metadata"].update(metadata)
        return {"status": "success"}


async def _store_document(kb, content):
    return await man_page_store.store_page_document(kb, content, {"category": "system/manpages"}, "man-printf.1")


@pytest.mark.asyncio
async def test_the_host_scan_document_takes_a_change_of_its_own_text(monkeypatch):
    monkeypatch.setattr(man_page_store, "chunk_texts", lambda content: content.split("|"))
    kb = _DocKb()
    await _store_document(kb, "one|two")

    assert (await _store_document(kb, "one|second edition"))["status"] == "success"
    assert [fact["content"] for fact in kb.facts.values()] == ["one", "second edition"]


@pytest.mark.parametrize("new", ["one|second edition", "one"], ids=["chunk-rewritten", "chunk-dropped"])
@pytest.mark.parametrize("recorded", [True, False], ids=["ingested", "stored-before-digests"])
@pytest.mark.asyncio
async def test_the_host_scan_keeps_a_persons_edit(monkeypatch, new, recorded):
    monkeypatch.setattr(man_page_store, "chunk_texts", lambda content: content.split("|"))
    kb = _DocKb()
    await _store_document(kb, "one|two")
    edited = kb.facts[man_page_store.chunk_fact_id("man-printf.1", 1)]
    edited["content"] = "my own note"
    edited["metadata"]["updated_at"] = "2027-01-01T00:00:00+00:00"  # as update_fact stamps an edit
    if not recorded:
        del edited["metadata"][man_page_store.TEXT_DIGEST]

    assert (await _store_document(kb, new))["status"] == "kept"
    assert [fact["content"] for fact in kb.facts.values()] == ["one", "my own note"]


@pytest.mark.parametrize("new,status", [("one|second edition", "success"), ("one", "kept")], ids=["rewrite", "drop"])
@pytest.mark.asyncio
async def test_an_untouched_document_stored_before_digests_is_rewritten_but_not_dropped(monkeypatch, new, status):
    monkeypatch.setattr(man_page_store, "chunk_texts", lambda content: content.split("|"))
    kb = _DocKb()
    await _store_document(kb, "one|two")
    for fact in kb.facts.values():
        del fact["metadata"][man_page_store.TEXT_DIGEST]

    assert (await _store_document(kb, new))["status"] == status


@pytest.mark.asyncio
async def test_the_host_scan_counts_a_kept_document_as_kept(monkeypatch, pages):
    from api import knowledge_maintenance

    scanner, kb = _scanner(monkeypatch, pages[:1]), _DocKb()
    monkeypatch.setattr(scanner, "read_man_page_content", lambda _path, _command: "NAME printf, the first text")
    await knowledge_maintenance._process_vectorization(kb, scanner, scanner.scan_for_changes("host"), "host")
    (fact,) = kb.facts.values()
    fact.update(content="my own note", metadata={**fact["metadata"], "updated_at": "2027-01-01T00:00:00+00:00"})
    await asyncio.to_thread(pages[0].write_text, "NAME printf, second edition", encoding="utf-8")
    monkeypatch.setattr(scanner, "read_man_page_content", lambda _path, _command: "NAME printf, second edition")

    done = await knowledge_maintenance._process_vectorization(kb, scanner, scanner.scan_for_changes("host"), "host")

    assert (done["kept"], done["successful"], done["failed"]) == (1, 0, 0)
    assert [detail["status"] for detail in done["details"]] == ["kept"]
    assert [fact["content"] for fact in kb.facts.values()] == ["my own note"]


def test_of_one_page_in_two_folders_only_the_first_is_offered(monkeypatch, tmp_path):
    copies = []
    for folder in ("share", "local"):
        directory = tmp_path / folder / "man1"
        directory.mkdir(parents=True)
        copies.append(directory / "printf.1")
        copies[-1].write_text(f"NAME printf from {folder}", encoding="utf-8")
    scanner = _scanner(monkeypatch, copies)

    first = scanner.scan_for_changes(machine_id="host")
    scanner.record_stored(first["changes"]["added"])

    assert _offered(first) == [str(copies[0])]
    assert [entry["document_id"] for entry in first["changes"]["added"]] == ["man-printf"]
    copies[1].write_text("NAME printf, changed", encoding="utf-8")
    assert _offered(scanner.scan_for_changes(machine_id="host")) == []


@pytest.mark.parametrize("section", ["1", "3"])
def test_a_page_file_that_cannot_be_read_is_asked_from_man_by_its_section(monkeypatch, tmp_path, section):
    page = tmp_path / f"man{section}" / f"printf.{section}.gz"
    page.parent.mkdir()
    page.write_text("not gzip", encoding="utf-8")
    monkeypatch.setattr("autobot_shared.security.path_validator.validate_path", lambda path, **_kw: path)
    asked = MagicMock(return_value=SimpleNamespace(returncode=0, stdout="NAME printf", stderr=""))
    monkeypatch.setattr(fast_document_scanner.subprocess, "run", asked)

    assert FastDocumentScanner(_Redis()).read_man_page_content(str(page), "printf") == "NAME printf"

    assert asked.call_args.args[0] == ["man", section, "printf"]
