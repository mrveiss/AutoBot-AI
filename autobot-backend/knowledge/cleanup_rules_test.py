# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A clean-up removes only what ``knowledge.cleanup_rules`` names, and only after the exact set is confirmed.

The routes, the delete path and the claims are the real ones; Redis is fakeredis and the rows are a dict.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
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
from knowledge import cleanup_rules, ownership, search, search_filters
from knowledge.fact_claim import fact_claim
from knowledge.fact_repair import set_digest
from knowledge.facts import FactsMixin
from knowledge.ownership_index import OWNER_KEYS, OWNERSHIP_KEYS
from knowledge.quarantine import COLLECTION_FIELD
from knowledge.search_quality import AdvancedFilter
from knowledge.serving import SERVING_MARK_FIELDS, mark_superseded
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

    def hold(self, fact_id: str, metadata: dict, content: str = "same text", day: int = 1, row=True) -> None:
        self.redis_client.hset(f"fact:{fact_id}", mapping={"content": content, "metadata": json.dumps(metadata)})
        if row:
            created = datetime(2000, 1, day, tzinfo=timezone.utc)
            self.rows[fact_id] = {"content": content, "metadata": metadata, "created_at": created}


@pytest.fixture
def kb(monkeypatch) -> _KB:
    held = _KB()

    async def _load(fact_id):
        return held.rows.get(fact_id)

    async def _delete(fact_id):
        return held.rows.pop(fact_id, None) is not None

    async def _delete_as_checked(fact_id, checked, before_delete):
        await before_delete()
        held.rows.pop(fact_id, None)
        return "removed"

    monkeypatch.setattr("knowledge.fact_store.load_fact", _load)
    monkeypatch.setattr("knowledge.fact_store.delete_fact_as_checked", _delete_as_checked)
    monkeypatch.setattr("knowledge.fact_store.delete_fact", _delete)
    monkeypatch.setattr("knowledge.fact_store.while_stored", AsyncMock(return_value=False))
    monkeypatch.setattr(maintenance, "get_or_create_knowledge_base", AsyncMock(return_value=held))
    return held


def _confirmation(*ids: str) -> dict:
    return {"confirm_count": len(ids), "confirm_digest": set_digest(ids)}


async def _dedup(dry_run: bool = False, **confirmation) -> dict:
    return await maintenance.deduplicate_facts(admin_check=True, req=MagicMock(), dry_run=dry_run, **confirmation)


# ===== Duplicates =====


async def test_copies_go_only_after_their_number_and_digest_are_named(kb) -> None:
    kb.hold("new", dict(_OWN), day=2)
    kb.hold("old", dict(_OWN), day=1)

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
        {"metadata": {"verification_status": "pending_review"}},
        {"metadata": {"verification_status": "rejected"}},
        {"metadata": {"is_active": False}},
        {"metadata": {"valid_until": "2000-01-01T00:00:00+00:00"}},
        {"metadata": {"board_id": "b1"}},
        {"metadata": {"access_level": "general"}},
        {"metadata": {"tags": ["t1"]}},
        {"metadata": {"verified": True}},
        {"row": False},
    ],
    ids=str,
)
async def test_an_entry_that_is_not_a_plain_copy_stays(kb, second) -> None:
    kb.hold("first", dict(_OWN))
    kb.hold(
        "second", {**_OWN, **second.get("metadata", {})}, second.get("content", "same text"), 2, second.get("row", True)
    )

    assert (await _dedup(dry_run=True))["total_duplicates"] == 0


def _metadata_reads(source: str) -> set:
    """The names *source* reads from a metadata mapping with ``.get``."""
    return {
        node.args[0].value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and "metadata" in ast.unparse(node.func.value)
        and node.args
        and isinstance(node.args[0], ast.Constant)
    }


def _where_fields(where) -> set:
    """The metadata names a vector-store ``where`` clause filters on."""
    if isinstance(where, list):
        return set().union(*map(_where_fields, where))
    if not isinstance(where, dict):
        return set()
    return {key for key in where if not key.startswith("$")}.union(*map(_where_fields, where.values()))


def _search_filter_names() -> set:
    """The names ``knowledge.search`` puts into the filter of a query."""
    names = set()
    for node in ast.walk(ast.parse(inspect.getsource(search))):
        if not isinstance(node, ast.Assign):
            continue
        target = node.targets[0]
        if isinstance(target, ast.Subscript) and ast.unparse(target.value) == "filter_parts":
            names.add(target.slice.value)
        if ast.unparse(target) == "board_filter" and isinstance(node.value, ast.Dict):
            names.update(key.value for key in node.value.keys)
    return names


async def test_every_field_a_search_or_read_filters_on_is_part_of_the_place() -> None:
    filtered = {*SERVING_MARK_FIELDS, *OWNERSHIP_KEYS, *OWNER_KEYS, COLLECTION_FIELD}
    for source in (search_filters, ownership, AdvancedFilter):
        filtered |= _metadata_reads(inspect.getsource(source))
    filtered |= _where_fields(await search_filters.build_chromadb_permission_filter("u", "o", ["g"]))
    filtered |= _where_fields(search_filters.non_private_where())
    filtered |= _search_filter_names()

    compared = {*cleanup_rules._PLACE_KEYS, *cleanup_rules._LIST_KEYS}

    assert {"board_id", "category", "verified", "tags", "access_level", "is_active"} <= filtered
    assert filtered - compared == {"created_at"}  # the one the oldest is kept by


async def test_every_group_that_would_go_is_shown(kb) -> None:
    for number in range(51):
        for copy in ("a", "b"):
            kb.hold(f"{number}-{copy}", dict(_OWN), f"text {number}")

    preview = await _dedup(dry_run=True)
    shown = [fact_id for group in preview["duplicates"] for fact_id in group["removed_fact_ids"]]

    assert (len(shown), preview["awaiting_confirmation"]) == (51, 51)
    assert preview["awaiting_digest"] == set_digest(shown)


async def test_untitled_entries_with_different_texts_are_no_group(kb) -> None:
    kb.hold("a", dict(_OWN), "one")
    kb.hold("b", dict(_OWN), "two")

    assert (await _dedup(dry_run=True))["duplicate_groups_found"] == 0


async def test_a_copy_stays_when_the_kept_one_has_other_text_by_the_delete(kb) -> None:
    kb.hold("old", dict(_OWN))
    kb.hold("new", dict(_OWN), day=2)
    _, _, groups = await cleanup_rules.duplicate_groups(kb)
    kb.hold("old", dict(_OWN), "edited")

    removal = await cleanup_rules.delete_duplicates(kb, groups)

    assert (removal.deleted, removal.not_deleted) == (0, ["new"])
    assert "new" in kb.rows


async def test_a_held_claim_answers_busy_and_its_holder_can_delete(kb) -> None:
    kb.hold("f1", dict(_OWN))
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
    kb.hold("drive", {**connector, "file_path": "/name"}, "drive")
    kb.hold("gitlab", {**connector, "file_path": "src/app.py"}, "gitlab")
    kb.hold("upload", {"file_path": "docs/gone.md"}, "upload")
    kb.hold("gone", {**_DOC, "file_path": "docs/gone.md"}, "gone")
    kb.hold("kept", {**_DOC, "file_path": "docs/kept.md"}, "kept")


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


def _chats(folder) -> SimpleNamespace:
    return SimpleNamespace(_get_chats_directory=lambda: str(folder), list_sessions_fast=AsyncMock(return_value=[]))


@pytest.mark.parametrize("state", ["no-folder", "not-a-folder"])
async def test_a_chat_folder_that_cannot_be_read_stops_the_clean_up(tmp_path, state) -> None:
    folder = tmp_path / "chats"
    if state == "not-a-folder":
        await asyncio.to_thread(folder.write_text, "x", encoding="utf-8")

    with pytest.raises(HTTPException) as refused:
        await maintenance._existing_session_ids(_chats(folder))

    assert refused.value.status_code == 503


async def test_no_chats_is_an_ordinary_answer(tmp_path) -> None:
    assert await maintenance._existing_session_ids(_chats(tmp_path)) == set()


def test_a_chat_a_file_still_names_is_there(tmp_path) -> None:
    (tmp_path / "chat_s1.json").write_text("{}", encoding="utf-8")

    assert maintenance._named_on_disk(str(tmp_path), ["s1", "s2"]) == {"s1"}


async def test_a_session_clean_up_keeps_held_and_connector_entries(kb) -> None:
    session = {"source_session_id": "s1"}
    kb.hold("plain", dict(session), "a")
    kb.hold("held", {**session, **mark_superseded("chroma")}, "b")
    kb.hold("synced", {**session, "source_connector_id": "c1"}, "c")
    orphans = [{"fact_id": fact_id, "session_id": "s1"} for fact_id in ("plain", "held", "synced")]

    deleted, _, _ = await maintenance._delete_orphan_facts(kb, orphans, True)

    assert (deleted, sorted(kb.rows)) == (1, ["held", "synced"])


@pytest.mark.parametrize(
    "metadata",
    [
        {"collection": config.research_quarantine_collection},
        {"source_connector_id": "c1"},
        {"verification_status": "pending_review"},
    ],
)
async def test_retention_keeps_a_held_or_connector_entry(kb, metadata) -> None:
    from tasks.knowledge_retention import _delete_expired_fact

    kb.hold("kept", metadata)
    kb.redis_client.hset("fact:kept", "timestamp", "2000-01-01T00:00:00+00:00")

    assert await _delete_expired_fact(kb, "kept", 40, 30) == "skipped"
    assert "kept" in kb.rows


async def test_an_entry_is_empty_only_when_its_row_is_too(kb) -> None:
    kb.hold("text-in-row", {})
    kb.hold("empty", {}, "")
    for fact_id in ("text-in-row", "empty"):
        kb.redis_client.hset(f"fact:{fact_id}", "content", "")

    removal = await cleanup_rules.delete_empty_entries(kb, ["text-in-row", "empty"])

    assert (removal.deleted, sorted(kb.rows)) == (1, ["text-in-row"])


async def test_organisation_retention_keeps_an_entry_that_waits_for_review() -> None:
    from api.knowledge_organization import _expiry_rule

    expired = _expiry_rule(datetime(2001, 1, 1, tzinfo=timezone.utc))
    old = {"created_at": "2000-01-01T00:00:00+00:00"}

    assert expired("f1", json.dumps(old)) is True
    assert expired("f1", json.dumps({**old, "verification_status": "pending_review"})) is False


async def test_metadata_that_cannot_be_read_keeps_the_entry(kb) -> None:
    from tasks.knowledge_retention import _collect_expired_facts, _delete_expired_fact

    kb.hold("broken", {}, "", row=False)
    kb.redis_client.hset("fact:broken", mapping={"metadata": "{broken", "timestamp": "2000-01-01T00:00:00+00:00"})

    removal = await cleanup_rules.delete_empty_entries(kb, ["broken"])
    candidates, skipped = _collect_expired_facts(kb.redis_client, datetime(2001, 1, 1, tzinfo=timezone.utc))

    assert (removal.deleted, removal.not_deleted) == (0, ["broken"])
    assert (candidates, skipped) == ([], 1)
    assert await _delete_expired_fact(kb, "broken", 40, 30) == "skipped"
    assert kb.redis_client.exists("fact:broken")


async def test_an_empty_entry_is_judged_inside_its_claim(kb) -> None:
    kb.hold("empty", {}, "")
    taken, release = asyncio.Event(), asyncio.Event()

    async def _hold() -> None:
        async with fact_claim("empty"):
            taken.set()
            await release.wait()

    holder = asyncio.create_task(_hold())
    await taken.wait()
    removal = await cleanup_rules.delete_empty_entries(kb, ["empty"])
    release.set()
    await holder

    assert (removal.deleted, removal.not_deleted, "empty" in kb.rows) == (0, ["empty"], True)


# ===== Metadata that cannot be read =====


async def test_a_repair_gives_back_the_rows_metadata(kb) -> None:
    held = {**_OWN, "access_level": "user", "shared_with": ["u2"]}
    kb.hold("f1", held)
    kb.redis_client.hset("fact:f1", "metadata", "{broken")

    assert await cleanup_rules.restore_unreadable_metadata(kb, ["f1"]) == (1, [])
    assert json.loads(kb.redis_client.hget("fact:f1", "metadata")) == held


async def test_a_repair_judges_again_and_waits_for_no_other_change(kb) -> None:
    kb.hold("readable", dict(_OWN))
    kb.hold("busy", dict(_OWN))
    kb.redis_client.hset("fact:busy", "metadata", "{broken")
    taken, release = asyncio.Event(), asyncio.Event()

    async def _hold() -> None:
        async with fact_claim("busy"):
            taken.set()
            await release.wait()

    holder = asyncio.create_task(_hold())
    await taken.wait()
    answer = await cleanup_rules.restore_unreadable_metadata(kb, ["readable", "busy", "gone"])
    release.set()
    await holder

    assert answer == (0, ["busy"])
    assert kb.redis_client.hget("fact:busy", "metadata") == b"{broken"
    assert not kb.redis_client.exists("fact:gone")
