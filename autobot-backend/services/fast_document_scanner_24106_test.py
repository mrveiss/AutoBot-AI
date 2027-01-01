# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The changed-man-page scan offers a page until it is in the knowledge base (#24106)."""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from knowledge.ingest_sanitize import sanitize_fact_content
from services import fast_document_scanner
from services import man_page_ingestion as ingest
from services.fast_document_scanner import FastDocumentScanner


class _Kb:
    """The knowledge base as the ingestion path sees it: a known ``unique_key`` is ``duplicate`` whatever the text."""

    def __init__(self):
        self.texts: dict = {}
        self.writes: list = []
        self.refused: set = set()  # sections whose storage fails
        self.update_fails = False

    async def store_fact(self, content, metadata):
        key = metadata["unique_key"]
        if metadata["section"] in self.refused:
            return {"status": "error"}
        if key in self.texts:
            return {"status": "duplicate", "fact_id": key}
        self.texts[key] = sanitize_fact_content(content, dict(metadata))[0]
        self.writes.append(key)
        return {"status": "success", "fact_id": key}

    def get_fact(self, fact_id):
        return {"fact_id": fact_id, "content": self.texts[fact_id]}

    async def update_fact(self, fact_id, content):
        self.texts[fact_id] = sanitize_fact_content(content, {})[0]  # written before the vectors, as the real one
        self.writes.append(fact_id)
        return {"status": "error" if self.update_fails else "success", "fact_id": fact_id}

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

    assert scan()["items_failed"] == 1
    assert "second edition" not in kb.text_of("3")
    kb.update_fails = False
    scan()

    assert "second edition" in kb.text_of("3")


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
        return {"status": "success" if content == str(pages[0]) else "error"}

    counts = await knowledge_tasks._store_scan_results_to_kb(
        SimpleNamespace(store_fact=store_fact), {"parsed_content": parsed}, scanner
    )

    assert counts == (1, 1)
    assert _offered(scanner.scan_for_changes(machine_id="host")) == [str(pages[1])]


@pytest.mark.asyncio
async def test_the_host_scan_records_only_what_was_vectorized(monkeypatch, pages):
    from api import knowledge_maintenance

    scanner = _scanner(monkeypatch, pages)
    monkeypatch.setattr(scanner, "read_man_page_content", lambda path, _command: f"NAME printf in {path}")
    scan = scanner.scan_for_changes(machine_id="host")

    async def add_document(content, metadata, doc_id):
        return {"status": "duplicate" if doc_id == "man-printf.1" else "error"}

    await knowledge_maintenance._process_vectorization(
        SimpleNamespace(add_document=add_document), scanner, scan, "host"
    )

    assert _offered(scanner.scan_for_changes(machine_id="host")) == [str(pages[1])]


@pytest.mark.parametrize("damage", ["empty", "unparsable"])
def test_the_scan_task_offers_a_page_without_text_again_only_when_it_changes(monkeypatch, tmp_path, damage):
    page = tmp_path / ("blank.1" if damage == "empty" else "broken.1.gz")
    page.write_text("" if damage == "empty" else "not gzip", encoding="utf-8")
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
