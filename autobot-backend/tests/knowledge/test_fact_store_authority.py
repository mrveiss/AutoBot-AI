# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Knowledge facts have a durable system of record (#15663, closing #12733).

#12733 is reproducible as a sentence: wipe the Redis keys and the knowledge base
is gone, because the ``fact:<id>`` hash was the only place a fact had ever been
written. These tests hold the shape that makes that impossible -- the row is
written first, it answers on its own when Redis has nothing, and every Redis key
is reconstructible from it.

``test_a_fact_survives_its_redis_projection_being_gone`` is the one that would
have caught #12733 before it shipped: it empties Redis and asserts the fact is
still there. ``test_a_redis_only_fact_is_adopted_into_the_durable_store`` covers
the window before that is true of a given fact — the table is created empty, so
until a fact is adopted it is still Redis-only.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.ext.compiler import compiles

import knowledge.facts as facts_module
from knowledge import fact_store
from models.knowledge_fact import KnowledgeFact
from testkit.fake_claim_store import fact_claim_store  # noqa: F401 -- autouse
from tests.helpers._fake_kb import FactsFakeKB

_LEGACY = ({"content": "legacy body", "metadata": '{"category": "old"}'}, {"category": "old"})


def _kb_with_projected(keys):
    """A knowledge base whose Redis scan returns *keys*."""

    async def _scan(match, count):
        for key in keys:
            yield key

    return FactsFakeKB(fake_redis=MagicMock(scan_iter=_scan))


def _passthrough(f, *args, **kwargs):
    """Run ``asyncio.to_thread(fn, ...)`` inline so MagicMock calls are recorded."""
    return f(*args, **kwargs)


@pytest.mark.asyncio
async def test_the_durable_row_is_written_before_the_redis_projection():
    """Order is the guarantee: a fact reported stored has been recorded.

    If the projection went first, a failure between the two writes would leave a
    fact that exists in a cache and nowhere else -- which is the state #12733
    found the knowledge base in.
    """
    kb = FactsFakeKB()
    order = []

    async def _persist(*_args, **_kwargs):
        order.append("postgres")

    async def _project(*_args, **_kwargs):
        order.append("redis")

    with (
        patch("knowledge.fact_store.persist_fact", new=AsyncMock(side_effect=_persist)),
        patch.object(facts_module.FactsMixin, "_project_fact_to_redis", new=AsyncMock(side_effect=_project)),
        patch.object(facts_module.FactsMixin, "_vectorize_fact_in_chromadb", new=AsyncMock()),
    ):
        result = await kb._store_and_vectorize_fact("fact-1", "content", {})

    assert result["status"] == "success"
    assert order == ["postgres", "redis"]


@pytest.mark.asyncio
async def test_a_fact_survives_its_redis_projection_being_gone():
    """The #12733 scenario, as a test. Empty Redis, fact still readable."""
    kb = FactsFakeKB()
    kb.redis_client.hgetall = MagicMock(return_value={})

    row = {"content": "the surviving fact", "metadata": {"category": "kb"}}
    with (
        patch("knowledge.fact_projection.asyncio.to_thread", side_effect=_passthrough),
        patch("knowledge.fact_store.load_fact", new=AsyncMock(return_value=row)),
    ):
        decoded, metadata = await kb._read_fact_for_write("fact-1")

    assert decoded["content"] == "the surviving fact"
    assert metadata == {"category": "kb"}


@pytest.mark.asyncio
async def test_an_unknown_fact_is_still_unknown():
    """The fallback must not invent facts: no hash and no row means not found."""
    kb = FactsFakeKB()
    kb.redis_client.hgetall = MagicMock(return_value={})

    with (
        patch("knowledge.fact_projection.asyncio.to_thread", side_effect=_passthrough),
        patch("knowledge.fact_store.load_fact", new=AsyncMock(return_value=None)),
    ):
        assert await kb._read_fact_for_write("fact-1") is None


@pytest.mark.asyncio
async def test_deduplication_falls_back_to_the_durable_row():
    """A missing dedup index means a stale projection, not an absent fact.

    Answering "no duplicate" from an empty index is how one fact becomes two.
    """
    kb = FactsFakeKB()
    kb.redis_client.get = MagicMock(return_value=None)

    with (
        patch("knowledge.fact_projection.asyncio.to_thread", side_effect=_passthrough),
        patch("knowledge.fact_store.facts_for_content_hash", new=AsyncMock(return_value=[("fact-existing", {})])),
    ):
        found = await kb._find_existing_fact("some content", {})

    assert found == "fact-existing"


@pytest.mark.asyncio
async def test_every_redis_key_is_rebuilt_from_the_rows():
    """Rule 2, executable: the projection is reconstructible, so losing it is cheap."""
    kb = FactsFakeKB()
    projected = []
    rows = {"a": ("first", {"category": "one"}), "b": ("second", {"category": "two"})}

    async def _project(_kb, fact_id, content, metadata):
        projected.append((fact_id, content, metadata.get("category")))

    async def _while_stored(fact_id, then):
        await then(*rows[fact_id])
        return True

    async def _batches(batch_size=500):  # noqa: ARG001 - signature parity with fact_store
        yield [
            {"fact_id": "a", "content": "first", "metadata": {"category": "one"}},
            {"fact_id": "b", "content": "second", "metadata": {"category": "two"}},
        ]

    with (
        patch("knowledge.fact_store.iter_facts", new=_batches),
        patch("knowledge.fact_store.while_stored", new=_while_stored),
        patch("knowledge.fact_projection.add_missing_projection", new=AsyncMock(side_effect=_project)),
    ):
        result = await kb.rebuild_fact_projections()

    assert result == {"status": "success", "rebuilt": 2, "failed": 0}
    assert projected == [("a", "first", "one"), ("b", "second", "two")]


@pytest.mark.asyncio
async def test_a_redis_only_fact_is_adopted_into_the_durable_store():
    """The migration creates the table empty, so legacy facts must be adopted.

    Without this, every fact that existed before #15663 stays Redis-only and the
    "durable system of record" is a promise about future writes only — the ones
    already at risk stay at risk.
    """
    kb = _kb_with_projected(["fact:legacy-1", "fact:already-2"])
    persisted = []

    async def _persist(fact_id, content, metadata, only_if_new):
        persisted.append((fact_id, content, only_if_new))
        return True

    with (
        patch("knowledge.fact_store.existing_fact_ids", new=AsyncMock(return_value={"already-2"})),
        patch("knowledge.fact_store.persist_fact", new=AsyncMock(side_effect=_persist)),
        patch.object(facts_module.FactsMixin, "_read_fact_for_write", new=AsyncMock(return_value=_LEGACY)),
    ):
        result = await kb.adopt_legacy_facts()

    assert result == {"status": "success", "adopted": 1, "already_durable": 1, "failed": 0}
    assert persisted == [("legacy-1", "legacy body", True)]


@pytest.mark.asyncio
async def test_a_concurrent_delete_is_not_counted_twice():
    """Neither store removed anything, so another caller already did the delete.

    Proceeding would decrement total_facts and total_vectors a second time for
    one fact, which is how a counter drifts away from the data it describes.
    """
    kb = FactsFakeKB()
    kb.redis_client.eval = MagicMock(return_value=[0, None])  # the hash-take script: nothing removed
    kb._decrement_stat = AsyncMock()

    with (
        patch("knowledge.fact_projection.asyncio.to_thread", side_effect=_passthrough),
        patch("knowledge.fact_store.delete_fact", new=AsyncMock(return_value=False)),
        patch("knowledge.fact_store.load_fact", new=AsyncMock(return_value=None)),
        patch("knowledge.fact_store.while_stored", new=AsyncMock(return_value=False)),
        patch.object(
            facts_module.FactsMixin,
            "_read_fact_for_write",
            new=AsyncMock(return_value=({"content": "gone"}, {})),
        ),
    ):
        result = await kb.delete_fact("fact-1")

    assert result["status"] == "error"
    kb._decrement_stat.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_update_does_not_resurrect_a_concurrently_deleted_fact():
    """No durable row and no Redis key means the delete won; do not rewrite it.

    The mirror case — no row but the key still present — is a fact created
    before #15663, and that one is adopted rather than refused.
    """
    kb = FactsFakeKB()
    kb.redis_client.exists = MagicMock(return_value=0)

    with (
        patch("knowledge.fact_projection.asyncio.to_thread", side_effect=_passthrough),
        patch("knowledge.fact_store.update_fact", new=AsyncMock(return_value=False)),
        patch("knowledge.fact_store.persist_fact", new=AsyncMock()) as persist,
        patch.object(
            facts_module.FactsMixin,
            "_read_fact_for_write",
            new=AsyncMock(return_value=({"content": "gone", "timestamp": ""}, {})),
        ),
    ):
        result = await kb.update_fact("fact-1", content="new body")

    assert result["status"] == "error"
    persist.assert_not_awaited()


@compiles(JSONB, "sqlite")
def _jsonb_as_json(element, compiler, **kw):
    return "JSON"


@pytest.fixture
async def fact_db(monkeypatch):
    """A real SQLite ``knowledge_facts`` table behind ``fact_store``'s session factory."""
    # In-memory test store, not a production engine.
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine
    async with engine.begin() as conn:
        await conn.run_sync(KnowledgeFact.__table__.create)
    session = AsyncSession(engine, expire_on_commit=False)
    session.add_all([KnowledgeFact(id="fact-a", content="a"), KnowledgeFact(id="fact-b", content="b")])
    await session.commit()
    monkeypatch.setattr(fact_store, "get_async_session_factory", lambda: lambda: session)
    yield
    await session.close()
    await engine.dispose()


@pytest.mark.asyncio
async def test_existing_fact_ids_returns_only_the_ids_that_have_a_row(fact_db):
    """The real id-only SQL: two seeded facts, three asked for, the two that exist come back."""
    found = await fact_store.existing_fact_ids(["fact-a", "fact-b", "fact-missing"])

    assert found == {"fact-a", "fact-b"}


@pytest.mark.asyncio
async def test_existing_fact_ids_with_no_ids_asks_nothing(monkeypatch):
    """An empty input answers an empty set without opening a session."""
    monkeypatch.setattr(fact_store, "get_async_session_factory", MagicMock(side_effect=AssertionError("queried")))

    assert await fact_store.existing_fact_ids([]) == set()


@pytest.mark.asyncio
async def test_metadata_of_document_reads_the_document_and_its_chunks_and_no_other(fact_db):
    """The real SQL; an underscore in an id stands for itself, not for any character (#24057)."""
    session = fact_store.get_async_session_factory()()
    for fact_id in ("doc_1", "doc_1:chunk:7", "docX1:chunk:1", "doc_10", "doc_10:chunk:1"):
        session.add(KnowledgeFact(id=fact_id, content="c", metadata_json={"of": fact_id}))
    await session.commit()

    found = await fact_store.metadata_of_document("doc_1", "doc_1:chunk:")

    assert sorted(about["of"] for about in found) == ["doc_1", "doc_1:chunk:7"]


@pytest.fixture
async def counted_queries(fact_db, monkeypatch):
    """The SQL statements the store really sends, with batches of two facts."""
    sent = []
    engine = fact_store.get_async_session_factory()().bind.sync_engine
    event.listen(engine, "before_cursor_execute", lambda _c, _cur, statement, *_a: sent.append(statement))
    monkeypatch.setattr("knowledge.fact_projection.FACT_SCAN_BATCH_SIZE", 2)
    monkeypatch.setattr(fact_store, "_note_for_embedding_switch", AsyncMock())
    return sent


@pytest.mark.asyncio
@pytest.mark.parametrize("scanned, expected", [(["a", "b"], 1), (["a", "b", "a", "b"], 1), (["a", "b", "c"], 2)])
async def test_facts_already_adopted_cost_one_query_per_batch(counted_queries, scanned, expected):
    """#15742: every start after the first asks once per batch, not once per fact; a key scanned twice is asked once."""
    session = fact_store.get_async_session_factory()()
    session.add(KnowledgeFact(id="fact-c", content="c"))
    await session.commit()
    counted_queries.clear()

    result = await _kb_with_projected([f"fact:fact-{name}" for name in scanned]).adopt_legacy_facts()

    assert result == {"status": "success", "adopted": 0, "already_durable": len(set(scanned)), "failed": 0}
    assert len(counted_queries) == expected, counted_queries


@pytest.mark.asyncio
async def test_one_batch_that_times_out_is_tried_again_and_costs_the_others_nothing(monkeypatch):
    """The start that raised this (#15742): the first query timed out, and no fact at all was looked at."""
    monkeypatch.setattr("knowledge.fact_projection.FACT_SCAN_BATCH_SIZE", 1)
    lookup = AsyncMock(side_effect=[TimeoutError(), {"b"}, set()])

    with (
        patch("knowledge.fact_store.existing_fact_ids", new=lookup),
        patch("knowledge.fact_store.persist_fact", new=AsyncMock(return_value=True)) as persist,
        patch.object(facts_module.FactsMixin, "_read_fact_for_write", new=AsyncMock(return_value=_LEGACY)),
    ):
        result = await _kb_with_projected(["fact:a", "fact:b"]).adopt_legacy_facts()

    assert [call.args[0] for call in lookup.await_args_list] == [["a"], ["b"], ["a"]]
    assert result == {"status": "success", "adopted": 1, "already_durable": 1, "failed": 0}
    persist.assert_awaited_once_with("a", "legacy body", {"category": "old"}, only_if_new=True)


@pytest.mark.asyncio
async def test_a_fact_that_cannot_be_adopted_is_counted_and_the_next_one_is_adopted(monkeypatch):
    """Not a success: the caller and the log learn how many facts are still only on Redis."""

    tried = []

    async def _persist(fact_id, content, metadata, only_if_new):
        tried.append(fact_id)
        if fact_id == "bad":
            raise ValueError("refused")
        return True

    with (
        patch("knowledge.fact_store.existing_fact_ids", new=AsyncMock(return_value=set())),
        patch("knowledge.fact_store.persist_fact", new=AsyncMock(side_effect=_persist)),
        patch.object(facts_module.FactsMixin, "_read_fact_for_write", new=AsyncMock(return_value=_LEGACY)),
    ):
        result = await _kb_with_projected(["fact:bad", "fact:good"]).adopt_legacy_facts()

    assert result == {"status": "incomplete", "adopted": 1, "already_durable": 0, "failed": 1}
    assert tried == ["bad", "good", "bad"]


@pytest.mark.asyncio
async def test_a_row_written_since_the_batch_was_checked_is_not_overwritten(counted_queries):
    """The older Redis hash must not replace a newer row, and the fact still shows in the counts."""
    with (
        patch("knowledge.fact_store.existing_fact_ids", new=AsyncMock(return_value=set())),
        patch.object(facts_module.FactsMixin, "_read_fact_for_write", new=AsyncMock(return_value=_LEGACY)),
    ):
        result = await _kb_with_projected(["fact:fact-a"]).adopt_legacy_facts()

    assert result == {"status": "success", "adopted": 0, "already_durable": 1, "failed": 0}
    assert (await fact_store.load_fact("fact-a"))["content"] == "a"


@pytest.mark.asyncio
@pytest.mark.parametrize("damaged", [{"content": "text", "metadata": '{"owner_id": "al'}, {"metadata": "{}"}])
async def test_a_damaged_hash_gets_no_row_and_is_named_without_its_text(counted_queries, damaged):
    """A row without the owner, or without the text, would pass for the fact at every later start."""
    kb = _kb_with_projected(["fact:broken"])
    kb.redis_client.hgetall = MagicMock(return_value=damaged)

    with patch("knowledge.fact_projection.logger") as log:
        result = await kb.adopt_legacy_facts()

    assert result == {"status": "incomplete", "adopted": 0, "already_durable": 0, "failed": 1}
    assert await fact_store.load_fact("broken") is None
    said = str(log.mock_calls)
    assert "broken" in said and "owner_id" not in said
    assert [call[0] for call in kb.redis_client.method_calls] == ["hgetall", "hgetall"], "only read, never changed"


@pytest.mark.asyncio
async def test_a_redis_that_cannot_be_read_is_not_reported_as_no_facts():
    kb = FactsFakeKB(fake_redis=MagicMock(scan_iter=MagicMock(side_effect=ConnectionError("redis is away"))))

    with pytest.raises(ConnectionError):
        await kb.adopt_legacy_facts()
