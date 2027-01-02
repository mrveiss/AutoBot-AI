# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A clean-up removes only what ``knowledge.cleanup_rules`` names, and only after the exact set is confirmed.

The routes, the delete path and the claims are the real ones; Redis is fakeredis and the rows are a dict.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import fakeredis.aioredis
import pytest
from fastapi import HTTPException

from api import knowledge_maintenance as maintenance
from autobot_shared.ssot_config import config
from knowledge import cleanup_rules
from knowledge.fact_claim import fact_claim
from knowledge.fact_repair import set_digest
from knowledge.facts import FactsMixin
from knowledge.serving import mark_superseded
from testkit.fake_claim_store import fact_claim_store  # noqa: F401 -- autouse

_OWN = {"owner_id": "u1", "visibility": "private"}
_DOC = {"source": "autobot_documentation"}


class _KB(FactsMixin):
    """The real delete over a fake Redis and rows held in a dict."""

    def __init__(self) -> None:
        server = fakeredis.FakeServer()
        self.redis_client = fakeredis.FakeRedis(server=server)
        self._aio = fakeredis.aioredis.FakeRedis(server=server)
        self.rows: dict = {}
        self.ownership_manager = None
        self.ensure_initialized = self._schedule_bm25_refresh = MagicMock()
        self._vector_delete_or_none = AsyncMock(return_value=None)
        self._increment_stat = self._decrement_stat = AsyncMock()

    def redis(self):
        return self._aio

    def add(self, fact_id: str, metadata: dict, content: str = "same text", day: int = 1, row=True) -> None:
        self.redis_client.hset(f"fact:{fact_id}", mapping={"content": content, "metadata": json.dumps(metadata)})
        if row:
            created = datetime(2000, 1, day, tzinfo=timezone.utc)
            self.rows[fact_id] = {"content": content, "metadata": metadata, "created_at": created}


@pytest.fixture
def kb(monkeypatch) -> _KB:
    held = _KB()

    async def _load(fact_id):
        return held.rows.get(fact_id)

    async def _delete_as_checked(fact_id, checked, before_delete):
        await before_delete()
        held.rows.pop(fact_id, None)
        return "removed"

    monkeypatch.setattr("knowledge.fact_store.load_fact", _load)
    monkeypatch.setattr("knowledge.fact_store.delete_fact_as_checked", _delete_as_checked)
    monkeypatch.setattr("knowledge.fact_store.while_stored", AsyncMock(return_value=False))
    monkeypatch.setattr(maintenance, "get_or_create_knowledge_base", AsyncMock(return_value=held))
    return held


def _confirmation(*ids: str) -> dict:
    return {"confirm_count": len(ids), "confirm_digest": set_digest(ids)}


async def _dedup(dry_run: bool = False, **confirmation) -> dict:
    return await maintenance.deduplicate_facts(admin_check=True, req=MagicMock(), dry_run=dry_run, **confirmation)


# ===== Duplicates =====


async def test_copies_go_only_after_their_number_and_digest_are_named(kb) -> None:
    kb.add("new", dict(_OWN), day=2)
    kb.add("old", dict(_OWN), day=1)

    preview = await _dedup(dry_run=True)
    unnamed = await _dedup()
    other = await _dedup(**_confirmation("old"))

    assert (preview["awaiting_confirmation"], preview["awaiting_digest"]) == (1, set_digest(["new"]))
    assert (unnamed["deleted_count"], other["deleted_count"], sorted(kb.rows)) == (0, 0, ["new", "old"])
    assert (await _dedup(**_confirmation("new")))["deleted_count"] == 1
    assert sorted(kb.rows) == ["old"]


@pytest.mark.parametrize(
    "second",
    [
        {"content": "other text"},
        {"metadata": {"owner_id": "u2"}},
        {"metadata": {"visibility": "shared"}},
        {"metadata": {"shared_with": ["u3"]}},
        {"metadata": {"file_path": "b.md"}},
        {"metadata": {"document_id": "d1", "chunk_index": 1}},
        {"metadata": {"source_type": "connector", "source_connector_id": "c1"}},
        {"metadata": {"source_connector_id": "c1"}},
        {"metadata": {"category": "claude_code_memory"}},
        {"metadata": {"collection": config.research_quarantine_collection}},
        {"metadata": mark_superseded("chroma")},
        {"row": False},
    ],
    ids=str,
)
async def test_an_entry_that_is_not_a_plain_copy_stays(kb, second) -> None:
    kb.add("first", dict(_OWN))
    kb.add(
        "second", {**_OWN, **second.get("metadata", {})}, second.get("content", "same text"), 2, second.get("row", True)
    )

    assert (await _dedup(dry_run=True))["total_duplicates"] == 0


async def test_untitled_entries_with_different_texts_are_no_group(kb) -> None:
    kb.add("a", dict(_OWN), "one")
    kb.add("b", dict(_OWN), "two")

    assert (await _dedup(dry_run=True))["duplicate_groups_found"] == 0


async def test_a_copy_stays_when_the_kept_one_has_other_text_by_the_delete(kb) -> None:
    kb.add("old", dict(_OWN))
    kb.add("new", dict(_OWN), day=2)
    _, _, groups = await cleanup_rules.duplicate_groups(kb)
    kb.add("old", dict(_OWN), "edited")

    removal = await cleanup_rules.delete_duplicates(kb, groups)

    assert (removal.deleted, removal.not_deleted) == (0, ["new"])
    assert "new" in kb.rows


async def test_a_held_claim_answers_busy_and_its_holder_can_delete(kb) -> None:
    kb.add("f1", dict(_OWN))
    taken, release = asyncio.Event(), asyncio.Event()

    async def _hold() -> None:
        async with fact_claim("f1"):
            taken.set()
            await release.wait()

    holder = asyncio.create_task(_hold())
    await taken.wait()
    refused = await kb.delete_fact("f1")
    release.set()
    await holder

    assert (refused["status"], refused["busy"], "f1" in kb.rows) == ("error", True, True)
    async with fact_claim("f1"):  # the same request re-enters its own claim
        assert (await kb.delete_fact("f1"))["status"] == "success"


# ===== Documentation entries whose file is gone =====


def _documentation(kb: _KB, monkeypatch, root) -> None:
    monkeypatch.setattr(maintenance, "PATH", SimpleNamespace(PROJECT_ROOT=root))
    connector = {"source_type": "connector", "source_connector_id": "c1"}
    kb.add("drive", {**connector, "file_path": "/name"}, "drive")
    kb.add("gitlab", {**connector, "file_path": "src/app.py"}, "gitlab")
    kb.add("upload", {"file_path": "docs/gone.md"}, "upload")
    kb.add("gone", {**_DOC, "file_path": "docs/gone.md"}, "gone")
    kb.add("kept", {**_DOC, "file_path": "docs/kept.md"}, "kept")


async def _orphans(**confirmation) -> dict:
    return await maintenance.cleanup_orphaned_facts(admin_check=True, req=MagicMock(), dry_run=False, **confirmation)


async def test_only_a_documentation_entry_whose_file_is_gone_is_an_orphan(kb, monkeypatch, tmp_path) -> None:
    (tmp_path / "docs").mkdir()
    await asyncio.to_thread((tmp_path / "docs" / "kept.md").write_text, "x", encoding="utf-8")
    _documentation(kb, monkeypatch, tmp_path)

    unnamed = await _orphans()
    confirmed = await _orphans(**_confirmation("gone"))

    assert (unnamed["deleted_count"], unnamed["awaiting_digest"]) == (0, set_digest(["gone"]))
    assert confirmed["deleted_count"] == 1
    assert sorted(kb.rows) == ["drive", "gitlab", "kept", "upload"]


@pytest.mark.parametrize("base", ["no-root", "empty-docs"])
async def test_a_base_that_cannot_be_read_stops_the_clean_up(kb, monkeypatch, tmp_path, base) -> None:
    root = tmp_path / "absent" if base == "no-root" else tmp_path
    if base == "empty-docs":
        (tmp_path / "docs").mkdir()
    _documentation(kb, monkeypatch, root)

    answer = await _orphans(**_confirmation("gone"))

    assert (answer["status"], answer["reason"]) == ("stopped", "documentation_root_unreadable")
    assert len(kb.rows) == 5


# ===== Chats, retention, empty entries =====


@pytest.mark.parametrize("state", ["no-folder", "no-listing"])
async def test_chats_that_cannot_be_listed_stop_the_clean_up(tmp_path, state) -> None:
    folder = tmp_path if state == "no-listing" else tmp_path / "absent"
    await asyncio.to_thread((tmp_path / "chat_s1.json").write_text, "{}", encoding="utf-8")
    manager = SimpleNamespace(_get_chats_directory=lambda: str(folder), list_sessions_fast=AsyncMock(return_value=[]))

    with pytest.raises(HTTPException) as refused:
        await maintenance._existing_session_ids(manager)

    assert refused.value.status_code == 503


def test_a_chat_a_file_still_names_is_there(tmp_path) -> None:
    (tmp_path / "chat_s1.json").write_text("{}", encoding="utf-8")

    assert maintenance._named_on_disk(str(tmp_path), ["s1", "s2"]) == {"s1"}


async def test_a_session_clean_up_keeps_held_and_connector_entries(kb) -> None:
    session = {"source_session_id": "s1"}
    kb.add("plain", dict(session), "a")
    kb.add("held", {**session, **mark_superseded("chroma")}, "b")
    kb.add("synced", {**session, "source_connector_id": "c1"}, "c")
    orphans = [{"fact_id": fact_id, "session_id": "s1"} for fact_id in ("plain", "held", "synced")]

    deleted, _, _ = await maintenance._delete_orphan_facts(kb, orphans, True)

    assert (deleted, sorted(kb.rows)) == (1, ["held", "synced"])


@pytest.mark.parametrize(
    "metadata", [{"collection": config.research_quarantine_collection}, {"source_connector_id": "c1"}]
)
async def test_retention_keeps_a_held_or_connector_entry(kb, metadata) -> None:
    from tasks.knowledge_retention import _delete_expired_fact

    kb.add("kept", metadata)
    kb.redis_client.hset("fact:kept", "timestamp", "2000-01-01T00:00:00+00:00")

    assert await _delete_expired_fact(kb, "kept", 40, 30) == "skipped"
    assert "kept" in kb.rows


async def test_an_entry_is_empty_only_when_its_row_is_too(kb) -> None:
    kb.add("text-in-row", {})
    kb.add("empty", {}, "")
    for fact_id in ("text-in-row", "empty"):
        kb.redis_client.hset(f"fact:{fact_id}", "content", "")

    removal = await cleanup_rules.delete_empty_entries(kb, ["text-in-row", "empty"])

    assert (removal.deleted, sorted(kb.rows)) == (1, ["text-in-row"])
