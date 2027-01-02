# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The startup documentation index run is finished by one worker, and a run cut short is taken up (#24613)."""

import asyncio
import itertools
import logging
import re
import threading
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from fakeredis import FakeRedis, FakeServer
from fakeredis.aioredis import FakeRedis as FakeAsyncRedis

from autobot_shared.eventually import eventually
from autobot_shared.leader_lease import LeaderLease
from knowledge.backends import InMemoryClient
from services.knowledge import doc_index_batches
from services.knowledge import doc_index_lease as runs
from services.knowledge import doc_indexer
from services.knowledge.doc_indexer import IndexResult

from .test_doc_indexer import _make_service

STORE = "http://chroma.example:8000"
OTHER = "/work/tree/data/chromadb"


class _Cut(BaseException):
    """The run ends here, as a cancel would end it."""


class _Embedder:
    """Stand-in model: notes which document each batch is of; *hook* may block or end the run there."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.hook = lambda _name: None

    def get_text_embedding_batch(self, texts: list[str]) -> list[list[float]]:
        name = re.search(r"(doc\d|second)", " ".join(texts)).group(1)
        self.asked.append(name)
        self.hook(name)
        return [[0.1] * 8 for _ in texts]


def _cut_at(wanted: str):
    def _hook(name: str) -> None:
        if name == wanted:
            raise _Cut

    return _hook


def _fails(_name: str) -> None:
    raise ConnectionError("model away")


def _empty_collection():
    return InMemoryClient().get_or_create_collection("autobot_docs")


@pytest.fixture
def docs(tmp_path: Path, monkeypatch) -> list[Path]:
    (tmp_path / "docs").mkdir()
    paths = [tmp_path / "docs" / f"doc{n}.md" for n in range(3)]
    for n, path in enumerate(paths):
        path.write_text("# Doc\n\n" + f"doc{n} " * 80, encoding="utf-8")
    monkeypatch.setattr(doc_indexer, "HASH_CACHE_FILE", tmp_path / "hashes.json")
    monkeypatch.setattr(doc_indexer, "_select_files", lambda *_a, **_k: [(str(p), 1) for p in paths])
    return paths


@pytest.fixture
def indexer(docs: list[Path]):
    service = _make_service(root_dir=docs[0].parent.parent)
    service._llm_service, service._needs_reindex, service._store = None, False, STORE
    service._embed_model, service._collection = _Embedder(), _empty_collection()
    service._run_kb_synthesis = AsyncMock()
    return service


@pytest.fixture
def server() -> FakeServer:
    return FakeServer()


@pytest_asyncio.fixture
async def redis(server: FakeServer):
    client = FakeAsyncRedis(server=server)
    yield client
    await client.aclose()


@pytest.fixture
def factory(redis):
    async def _factory(**_kwargs):
        return redis

    return _factory


@pytest.fixture(autouse=True)
def _no_pause(monkeypatch) -> None:
    monkeypatch.setattr(runs, "RETRY_PAUSE_S", 0)


def _lease(factory) -> LeaderLease:
    return LeaderLease(runs.DOC_INDEX_RUN_KEY, refresh_s=0.01, client_factory=factory)


def _finished() -> MagicMock:
    indexer = MagicMock()
    indexer.index_all = AsyncMock(return_value=IndexResult(success=1))
    return indexer


def _hashed() -> set[str]:
    return {path for path, value in doc_indexer._load_hash_cache().items() if value}


async def test_a_lost_lease_is_taken_up_and_only_missing_documents_are_embedded(
    indexer, redis, factory, server
) -> None:
    reached, resume = threading.Event(), threading.Event()
    model = indexer._embed_model

    def _stand_still(name: str) -> None:
        if name == "doc1" and not reached.is_set():
            reached.set()
            resume.wait(5)

    model.hook = _stand_still
    running = asyncio.create_task(runs.index_until_finished(indexer, factory, _lease(factory)))
    try:
        assert await asyncio.to_thread(reached.wait, 5)
        await redis.set(runs.DOC_INDEX_RUN_KEY, "another-worker")
        seen = FakeRedis(server=server)
        await eventually(lambda: seen.hget(runs.state_key(), "ended_at"), watch=running)
        await redis.delete(runs.DOC_INDEX_RUN_KEY)
        result = await asyncio.wait_for(running, timeout=5)
    finally:
        resume.set()

    assert model.asked == ["doc0", "doc1", "doc1", "doc2"]
    assert (result.success, result.skipped) == (2, 1)
    assert len(_hashed()) == 3
    status = await runs.run_status(factory)
    assert (status["complete"], status["attempts"], status["another_attempt_follows"]) == (True, 2, False)


async def test_a_run_that_keeps_losing_the_lease_stops_at_the_bound(redis, factory, monkeypatch) -> None:
    monkeypatch.setattr(runs, "RUN_ATTEMPTS", 3)

    async def _loses(**_kwargs):
        await redis.delete(runs.DOC_INDEX_RUN_KEY)
        await asyncio.Event().wait()

    indexer = MagicMock()
    indexer.index_all = AsyncMock(side_effect=_loses)

    assert await asyncio.wait_for(runs.index_until_finished(indexer, factory, _lease(factory)), 5) is None

    status = await runs.run_status(factory)
    assert (indexer.index_all.await_count, status["attempts"]) == (3, 3)
    assert (status["complete"], status["another_attempt_follows"]) == (False, False)
    assert status["ended_at"]

    later = _finished()  # another worker of the same start shares the bound
    assert await runs.index_until_finished(later, factory) is None
    later.index_all.assert_not_awaited()


async def test_another_error_is_tried_again_within_the_same_bound(factory) -> None:
    indexer = MagicMock()
    indexer.index_all = AsyncMock(side_effect=[ConnectionError("store restarting"), IndexResult(success=1)])

    result = await runs.index_until_finished(indexer, factory)

    assert result.success == 1 and indexer.index_all.await_count == 2


async def test_a_refused_run_is_an_ended_attempt(factory, monkeypatch) -> None:
    monkeypatch.setattr(runs, "RUN_ATTEMPTS", 2)
    refusal = IndexResult(total_files=2, errors=["the row count is unknown"])
    indexer = MagicMock()
    indexer.index_all = AsyncMock(side_effect=[refusal, IndexResult(success=2)])

    assert (await runs.index_until_finished(indexer, factory)).success == 2
    assert (await runs.run_status(factory))["complete"] is True


async def test_failed_documents_leave_the_run_incomplete_and_the_last_result_is_returned(factory, monkeypatch) -> None:
    monkeypatch.setattr(runs, "RUN_ATTEMPTS", 2)
    indexer = MagicMock()
    indexer.index_all = AsyncMock(return_value=IndexResult(success=100, failed=176))

    result = await runs.index_until_finished(indexer, factory)

    assert result.failed == 176 and indexer.index_all.await_count == 2
    status = await runs.run_status(factory)
    assert (status["complete"], status["another_attempt_follows"]) == (False, False)


async def test_an_attempt_that_ends_late_does_not_take_back_a_completed_run(factory) -> None:
    state = runs._RunState(factory)
    await state.end(complete=True)
    completed_at = (await runs.run_status(factory))["ended_at"]

    await state.end(complete=False)

    status = await runs.run_status(factory)
    assert (status["complete"], status["ended_at"]) == (True, completed_at)


class _Watched(LeaderLease):
    """A lease that says when another worker's has refused it."""

    def __init__(self, factory, worker_id: str = "waiting") -> None:
        super().__init__(runs.DOC_INDEX_RUN_KEY, worker_id=worker_id, client_factory=factory)
        self.refused = asyncio.Event()

    async def hold_or_refresh(self):
        held = await super().hold_or_refresh()
        if held is False:
            self.refused.set()
        return held


async def test_a_waiting_worker_does_nothing_once_the_holder_finished(redis, factory) -> None:
    await redis.set(runs.DOC_INDEX_RUN_KEY, "another-worker")
    indexer, lease = _finished(), _Watched(factory)
    waiting = asyncio.create_task(runs.index_until_finished(indexer, factory, lease))
    await asyncio.wait_for(lease.refused.wait(), 5)
    await redis.hset(runs.state_key(), "completed_at", "2027-01-01T00:00:00+00:00")

    assert await asyncio.wait_for(waiting, 5) is None
    indexer.index_all.assert_not_awaited()


async def test_a_waiting_worker_takes_over_from_a_holder_that_is_gone(redis, factory) -> None:
    await redis.set(runs.DOC_INDEX_RUN_KEY, "another-worker")
    indexer, lease = _finished(), _Watched(factory)
    waiting = asyncio.create_task(runs.index_until_finished(indexer, factory, lease))
    await asyncio.wait_for(lease.refused.wait(), 5)
    await redis.delete(runs.DOC_INDEX_RUN_KEY)

    assert (await asyncio.wait_for(waiting, 5)).success == 1


async def test_of_two_workers_exactly_one_finishes_the_run(factory) -> None:
    one, other = _Watched(factory, "one"), _Watched(factory, "other")

    async def _until_one_is_refused(**_kwargs):
        waits = [asyncio.ensure_future(lease.refused.wait()) for lease in (one, other)]
        _, pending = await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        for wait in pending:
            wait.cancel()
        return IndexResult(success=1)

    indexers = [MagicMock(), MagicMock()]
    for indexer in indexers:
        indexer.index_all = AsyncMock(side_effect=_until_one_is_refused)

    results = await asyncio.wait_for(
        asyncio.gather(
            runs.index_until_finished(indexers[0], factory, one),
            runs.index_until_finished(indexers[1], factory, other),
        ),
        5,
    )

    assert sum(result is not None for result in results) == 1
    assert sum(indexer.index_all.await_count for indexer in indexers) == 1


async def test_a_worker_that_redis_has_answered_starts_no_run_while_it_is_silent() -> None:
    async def _silent(**_kwargs):
        return None

    asked_often = asyncio.Event()
    answers = itertools.chain([False], itertools.repeat(None))
    calls = []

    async def _ask():
        calls.append(None)
        if len(calls) >= 4:
            asked_often.set()
        return next(answers)

    lease, indexer = MagicMock(), _finished()
    lease.hold_or_refresh = _ask
    waiting = asyncio.create_task(runs.index_until_finished(indexer, _silent, lease))
    await asyncio.wait_for(asked_often.wait(), 5)
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)

    indexer.index_all.assert_not_awaited()


async def test_with_no_redis_the_run_goes_ahead() -> None:
    async def _silent(**_kwargs):
        return None

    indexer = _finished()

    assert (await runs.index_until_finished(indexer, _silent)).success == 1
    assert await runs.run_status(_silent) is None


async def test_the_shutdown_ends_the_run_and_releases_the_lease(redis, factory) -> None:
    begun = asyncio.Event()

    async def _never_ends(**_kwargs):
        begun.set()
        await asyncio.Event().wait()

    indexer = MagicMock()
    indexer.index_all = AsyncMock(side_effect=_never_ends)
    runs.start_index_run(runs.index_until_finished(indexer, factory))
    await asyncio.wait_for(begun.wait(), 5)

    await asyncio.wait_for(runs.stop_index_run(), 5)

    assert runs._task.cancelled()
    assert await redis.get(runs.DOC_INDEX_RUN_KEY) is None


async def test_nothing_is_written_once_the_lease_time_has_passed(indexer, factory, monkeypatch) -> None:
    monkeypatch.setattr(runs, "RUN_ATTEMPTS", 1)
    lease = LeaderLease(runs.DOC_INDEX_RUN_KEY, client_factory=factory)  # no renewal within the test

    def _stand_still(_name: str) -> None:
        lease.held_until = 0.0  # the time passed while the model answered

    indexer._embed_model.hook = _stand_still

    assert await asyncio.wait_for(runs.index_until_finished(indexer, factory, lease), 5) is None

    assert indexer._collection.count() == 0 and _hashed() == set()
    assert (await runs.run_status(factory))["complete"] is False


@pytest.mark.parametrize("failed, outcome", [(0, "done"), (3, "incomplete")], ids=["done", "incomplete"])
def test_the_closing_line_says_whether_the_run_completed(caplog, failed: int, outcome: str) -> None:
    with caplog.at_level(logging.INFO, logger=runs.logger.name):
        runs.log_run_end(IndexResult(success=1, failed=failed))

    assert f"Doc Index: {outcome}" in caplog.text and f"{failed} failed" in caplog.text


# --- a full re-index that was cut short goes on with the documents that are missing ---------------------------


async def _cut_run(indexer, at: str, **run_args) -> None:
    indexer._embed_model.hook = _cut_at(at)
    with pytest.raises(_Cut):
        await indexer.index_all(**run_args)
    indexer._embed_model.hook = lambda _name: None
    indexer._embed_model.asked.clear()


async def test_into_an_emptied_store_the_old_hashes_are_not_believed(indexer) -> None:
    await indexer.index_all()
    indexer._collection = _empty_collection()  # also what a recreate for a new dimension leaves

    await _cut_run(indexer, "doc1")
    assert _hashed() == {"docs/doc0.md"}
    await indexer.index_all()

    assert indexer._embed_model.asked == ["doc1", "doc2"]


async def test_lost_before_the_first_document_it_starts_with_all_of_them(indexer) -> None:
    await indexer.index_all()
    indexer._collection = _empty_collection()

    await _cut_run(indexer, "doc0")
    await indexer.index_all()

    assert indexer._embed_model.asked == ["doc0", "doc1", "doc2"]


async def test_a_forced_run_into_another_store_is_not_refused_the_next_time(indexer) -> None:
    await indexer.index_all()
    indexer._collection, indexer._store = _empty_collection(), OTHER

    await _cut_run(indexer, "doc1", force=True)
    result = await indexer.index_all()

    assert result.errors == [] and indexer._embed_model.asked == ["doc1", "doc2"]


async def test_a_half_stored_or_failed_file_starts_a_run_and_a_deleted_one_does_not(indexer, docs) -> None:
    indexer._initialized = True
    await indexer.index_all()
    assert indexer.needs_indexing() is False

    indexer._write_hashes({"docs/gone.md": ""})
    assert indexer.needs_indexing() is False
    indexer._write_hashes({"docs/doc1.md": ""})
    assert indexer.needs_indexing() is True


async def test_a_single_file_that_fails_is_marked_to_be_done_again(indexer, docs) -> None:
    indexer._initialized = True
    await indexer.index_all()
    await asyncio.to_thread(docs[0].write_text, "# Doc\n\n" + "doc0 changed " * 60, encoding="utf-8")
    indexer._embed_model.hook = _fails

    result = await indexer.index_file(docs[0])

    assert result.failed == 1 and doc_indexer._load_hash_cache()["docs/doc0.md"] == ""
    indexer._embed_model.hook = lambda _name: None
    assert (await indexer.index_file(docs[0])).success == 1
    assert doc_indexer._load_hash_cache()["docs/doc0.md"]


async def test_a_document_stored_in_part_is_done_again(indexer, docs, monkeypatch) -> None:
    monkeypatch.setattr(doc_index_batches, "BATCH_SIZE", 1)
    await indexer.index_all()
    text = "## One\n\n" + "doc0 " * 80 + "\n\n## Two\n\n" + "second " * 80
    await asyncio.to_thread(docs[0].write_text, text, encoding="utf-8")

    await _cut_run(indexer, "second")
    await indexer.index_all()

    assert indexer._embed_model.asked == ["doc0", "second"]


async def test_a_mark_set_while_the_run_goes_on_outlasts_it(indexer) -> None:
    def _marked_meanwhile(name: str) -> None:
        if name == "doc2":  # the queue's re-index of a finished document failed
            indexer._write_hashes({"docs/doc0.md": ""})

    indexer._embed_model.hook = _marked_meanwhile

    await indexer.index_all()

    assert _hashed() == {"docs/doc1.md", "docs/doc2.md"}
    assert doc_indexer._load_hash_cache()["docs/doc0.md"] == ""


@pytest.mark.parametrize("force", [True, False], ids=["force", "first-run"])
async def test_every_document_of_a_run_over_everything_gets_its_hash(indexer, force: bool) -> None:
    await indexer.index_all(force=force)

    assert len(_hashed()) == 3
