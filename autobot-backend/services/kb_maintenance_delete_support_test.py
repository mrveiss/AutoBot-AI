# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The maintenance routes over facts in a dict, for the tests of their proposals and approvals (#21383).

Fakes only: no real Redis, knowledge base or database is touched.
"""

import contextlib
import json
import types
import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from api import knowledge_maintenance as routes
from api.schemas_knowledge import CleanupRequest
from chat_history.gone_chats import ChatFolders, ReadableChats
from knowledge.bulk import BulkOperationsMixin
from knowledge.fact_delete import FACT_NOT_FOUND
from knowledge.fact_projection import FactProjectionMixin
from knowledge.facts import FactsMixin
from services import kb_maintenance_candidates as candidates
from services import kb_maintenance_delete_action as action
from services.approval_execution import set_verified_decider
from tests.helpers._audit_double import audit_log_shim

ADMIN = {"id": str(uuid.uuid4()), "role": "admin", "username": "operator"}


def stored_fact(content="text", title="t", stored="2026-01-01T00:00:00+00:00", **metadata):
    """A ``fact:<id>`` hash as ``knowledge/facts.py`` writes it: content, metadata and a timestamp."""
    metadata = {"category": "c", "title": title, "timestamp": stored, **metadata}
    return {"content": content, "timestamp": stored, "metadata": metadata}


def _pipeline(kb):
    """A Redis pipeline over the fake's data: each queued read is answered when the pipeline runs."""
    reads: list = []
    pipe = MagicMock()
    pipe.hmget.side_effect = lambda key, *names: reads.append(lambda: [kb.stored(key).get(n) for n in names])
    pipe.hget.side_effect = lambda key, name: reads.append(lambda: kb.stored(key).get(name))
    pipe.hgetall.side_effect = lambda key: reads.append(lambda: kb.stored(key))
    pipe.scard.side_effect = lambda key: reads.append(lambda: 0)
    pipe.execute.side_effect = lambda: [read() for read in reads]
    return pipe


class FakeKB(BulkOperationsMixin):
    """The real bulk delete and clean-up over facts in a dict; ``removed`` and ``rebuilt`` record every write."""

    chromadb_collection = "kb_facts"

    def __init__(self, facts: dict):
        self.facts, self.tags, self.records = facts, [], {}
        self.removed, self.rebuilt, self.removed_tags = [], [], []
        self.redis_client = MagicMock()
        self.redis_client.scan.side_effect = lambda cursor, **kw: (0, [f"fact:{i}" for i in self.facts])
        self.redis_client.scan_iter.side_effect = self._scan_iter
        self.redis_client.pipeline.side_effect = lambda: _pipeline(self)
        self.redis_client.hget.side_effect = lambda key, name: self.stored(key).get(name)
        self.redis_client.hmget.side_effect = lambda key, names: [self.stored(key).get(n) for n in names]
        self.redis_client.exists.return_value = self.redis_client.scard.return_value = 0
        self.redis_client.hset.side_effect = self._hset

    def _scan_iter(self, match, count):
        return [f"fact:{i}" for i in self.facts] if match == "fact:*" else [f"tag:{t}" for t in self.tags]

    def stored(self, key: str) -> dict:
        fact = self.facts.get(key.removeprefix("fact:"))
        if fact is None:
            return {}
        metadata = fact["metadata"]
        return {**fact, "metadata": metadata if isinstance(metadata, str) else json.dumps(metadata)}

    async def delete_tag_globally(self, tag):
        self.removed_tags.append(tag)
        return {"success": True}

    async def delete_fact(self, fact_id, *, _skip_bm25_refresh=False):
        if self.facts.pop(fact_id, None) is None:
            return {"status": "error", "message": FACT_NOT_FOUND}
        self.removed.append(fact_id)
        return {"status": "success"}

    async def delete_fact_if_unchanged(self, fact_id, checked, *, _skip_bm25_refresh=False):
        return await self.delete_fact(fact_id, _skip_bm25_refresh=_skip_bm25_refresh)

    #: The real projection of a durable row, over the fake Redis.
    serve_what_is_stored = FactProjectionMixin.serve_what_is_stored
    _project_fact_to_redis = FactsMixin._project_fact_to_redis
    ownership_manager = None

    def redis(self):
        return types.SimpleNamespace(hget=AsyncMock(return_value=None))

    def _hset(self, key, field=None, value=None, mapping=None):
        fact_id = key.removeprefix("fact:")
        self.rebuilt.extend([fact_id] if mapping else [])
        self.facts.setdefault(fact_id, {}).update(mapping or {field: value})

    async def delete_selected_facts(self, fact_ids, confirm=False, approved=None):
        assert confirm is False, "a route must not delete"
        return {"success": True, "facts_to_delete": len(set(fact_ids) & set(self.facts))}

    def _schedule_bm25_refresh(self):
        pass


@pytest.fixture
def world(monkeypatch, tmp_path):
    (tmp_path / "still-here.txt").write_text("x", encoding="utf-8")
    lost = str(tmp_path / "gone.txt")
    kb = FakeKB(
        {
            "lost": stored_fact(title="a", file_path=lost, source_session_id="deleted-chat"),
            "kept": stored_fact(title="b", source_session_id="live-chat"),
            "copy": stored_fact(title="same", stored="2026-02-01T00:00:00+00:00"),
            "first": stored_fact(title="same"),
            "blank": stored_fact(content=" ", title="blank"),
        }
    )
    chats = types.SimpleNamespace(session_exists=AsyncMock(side_effect=lambda sid: sid == "live-chat"))
    audit = AsyncMock(return_value=True)
    created: list = []
    waiting: list = []

    class Gate:
        def __init__(self, session):
            pass

        async def create_approval(self, **kwargs):
            created.append(kwargs)
            return types.SimpleNamespace(id=uuid.uuid4(), status="pending")

    async def _pending(session, name, same_scope=None, *, or_sent_back=False):
        return next((a for a in waiting if or_sent_back and same_scope(a.context)), None)

    async def _load(fact_id):
        return kb.records.get(fact_id)

    async def _recorded(fact_ids):
        return set(fact_ids) & set(kb.records)

    monkeypatch.setattr("services.approval_gate_service.ApprovalGateService", Gate)
    monkeypatch.setattr(action, "pending_approval", _pending)
    monkeypatch.setattr("knowledge.fact_store.load_fact", _load)
    monkeypatch.setattr("knowledge.fact_store.existing_fact_ids", _recorded)
    monkeypatch.setattr("services.audit.audit.record_committed", audit_log_shim(audit))
    monkeypatch.setattr(action, "_kb", AsyncMock(return_value=kb))
    monkeypatch.setattr(action, "review_kb_proposal", AsyncMock(return_value=False))
    readable = ReadableChats(chats, ChatFolders(frozenset(), None))
    monkeypatch.setattr(candidates, "readable_chats", AsyncMock(return_value=readable))
    monkeypatch.setattr("chat_history.gone_chats.legacy_transcript_file", lambda chat_id: None)
    monkeypatch.setattr(action, "no_proposal_while", lambda name: contextlib.nullcontext())
    monkeypatch.setattr(routes, "get_or_create_knowledge_base", AsyncMock(return_value=kb))
    return types.SimpleNamespace(kb=kb, chats=chats, created=created, waiting=waiting, audit=audit, tmp_path=tmp_path)


def route_session():
    session = MagicMock()
    session.execute = AsyncMock()
    session.commit = AsyncMock()
    return session


def route_request():
    return types.SimpleNamespace(app=object())


def call_route(route, user=ADMIN, **kwargs):
    return route(admin_check=True, req=route_request(), current_user=user, session=route_session(), **kwargs)


ROUTES = {
    "orphans": lambda user=ADMIN: call_route(routes.cleanup_orphaned_facts, user, dry_run=False),
    "session_orphans": lambda user=ADMIN: call_route(
        routes.cleanup_session_orphan_facts, user, dry_run=False, preserve_important=True
    ),
    "duplicates": lambda user=ADMIN: call_route(routes.deduplicate_facts, user, dry_run=False),
    "cleanup": lambda user=ADMIN: call_route(
        routes.cleanup_knowledge_base, user, request=CleanupRequest(dry_run=False)
    ),
}
PROPOSED = {"orphans": ["lost"], "session_orphans": ["lost"], "duplicates": ["copy"], "cleanup": ["blank"]}


def approved_proposal(plan):
    approval = types.SimpleNamespace(
        id=uuid.uuid4(),
        status="approved",
        decided_by_user="alice",
        decided_at=datetime(2026, 12, 29, 9, 0, tzinfo=timezone.utc),
        requested_by_agent="kb-maintenance:operator",
        context={"action": action.ACTION, "channel": "api", "plan": plan},
    )
    set_verified_decider(approval, uuid.uuid4())
    return approval


async def propose(world, operation):
    reply = await ROUTES[operation]()
    assert reply["status"] == "pending_approval" and reply["approval_id"]
    return world.created[-1]["context"]["plan"]


def untouched(kb) -> bool:
    return (kb.removed, kb.rebuilt, kb.removed_tags) == ([], [], [])
