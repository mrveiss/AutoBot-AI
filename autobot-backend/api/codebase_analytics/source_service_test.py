# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
import asyncio
import shutil
from unittest.mock import AsyncMock, MagicMock

import pytest

from api.codebase_analytics import source_paths, source_service, source_storage, storage
from api.codebase_analytics.source_models import CodeSource, SourceStatus, SourceType
from autobot_shared.async_compat import fire_and_forget


@pytest.mark.asyncio
async def test_create_github_source_builds_and_saves(monkeypatch):
    saved = {}

    async def fake_save(src):
        saved["src"] = src
        return True

    monkeypatch.setattr(source_service, "save_source", fake_save)
    monkeypatch.setattr(source_service, "require_usable_source_credential", AsyncMock())  # its own test file
    src = await source_service.create_github_source(
        name="acme/site", repo="acme/site", credential_id="cred1", http_request=object(), auto_sync=False
    )
    assert src.source_type == SourceType.GITHUB
    assert src.repo == "acme/site"
    assert src.credential_id == "cred1"
    assert saved["src"].id == src.id


class TestDeleteSourceAndCleanupReportsAFailedRemoval:
    """#17036: a failed clone removal must be reported, never swallowed."""

    @pytest.mark.asyncio
    async def test_a_failed_rmtree_keeps_the_record_marked_cleanup_failed(self, monkeypatch, tmp_path):
        clone_dir = tmp_path / "src-1"
        clone_dir.mkdir()
        source = CodeSource(id="src-1", name="x", clone_path=str(clone_dir))

        monkeypatch.setattr(source_paths, "CODE_SOURCES_BASE", tmp_path)

        def _boom(path):
            raise OSError("permission denied")

        monkeypatch.setattr(shutil, "rmtree", _boom)

        saved = {}

        async def fake_save(src):
            saved["src"] = src
            return True

        monkeypatch.setattr(source_service, "save_source", fake_save)

        delete_called = {"value": False}

        async def fake_delete_source(_source_id):
            delete_called["value"] = True
            return True

        monkeypatch.setattr(source_storage, "delete_source", fake_delete_source)
        monkeypatch.setattr(source_storage, "get_source", lambda _sid: None)

        result = await source_service.delete_source_and_cleanup("src-1", source=source)

        assert result is False
        assert delete_called["value"] is False, "the record must not be dropped while the directory survives"
        assert saved["src"].status == SourceStatus.CLEANUP_FAILED
        # Fixed, non-exception-derived message (#17133 CodeQL information-
        # exposure review) -- error_message is stored on the record and
        # echoed by both the DELETE response and a later GET.
        assert saved["src"].error_message == "Clone directory removal failed; see server logs for the reason."
        assert clone_dir.exists(), "a failed rmtree must not be treated as if the directory were gone"

    @pytest.mark.asyncio
    async def test_a_successful_removal_still_deletes_the_record(self, monkeypatch, tmp_path):
        clone_dir = tmp_path / "src-2"
        clone_dir.mkdir()
        source = CodeSource(id="src-2", name="y", clone_path=str(clone_dir))

        monkeypatch.setattr(source_paths, "CODE_SOURCES_BASE", tmp_path)

        async def fake_delete_source(_source_id):
            return True

        monkeypatch.setattr(source_storage, "delete_source", fake_delete_source)
        monkeypatch.setattr(source_service, "_purge_source_index", AsyncMock())
        monkeypatch.setattr(source_service, "_purge_source_graph", AsyncMock())

        result = await source_service.delete_source_and_cleanup("src-2", source=source)

        assert result is True
        assert not clone_dir.exists()


class _GraphStore:
    """A sync collection holding two sources' graph records, with ChromaDB's get(where=)/delete(ids=)."""

    def __init__(self) -> None:
        self.records = {f"{sid}:n{i}": sid for sid in ("src-a", "src-b") for i in range(3)}

    def get(self, where=None, include=None, limit=None, offset=0) -> dict:
        wanted = where["source_id"]["$eq"]
        ids = [rid for rid, sid in self.records.items() if sid == wanted]
        ids = ids[offset : offset + limit] if limit else ids[offset:]
        return {"ids": ids, "metadatas": [{"record_type": "node", "source_id": self.records[rid]} for rid in ids]}

    def delete(self, ids) -> None:
        for rid in ids:
            self.records.pop(rid, None)


class TestDeletingASourceDeletesItsCodeGraph:
    """#23514: the user's delete is the approval; a failed purge is proposed, never only logged."""

    @staticmethod
    def _use(monkeypatch, collection) -> None:
        from api.codebase_analytics import storage

        async def get_collection():
            if isinstance(collection, Exception):
                raise collection
            return collection

        monkeypatch.setattr(storage, "get_code_graph_collection_async", get_collection)

    @pytest.mark.asyncio
    async def test_the_purge_removes_only_that_sources_records(self, monkeypatch):
        store = _GraphStore()
        self._use(monkeypatch, store)

        await source_service._purge_source_graph("src-a")

        assert set(store.records.values()) == {"src-b"}

    @pytest.mark.asyncio
    async def test_deleting_the_source_runs_the_graph_purge(self, monkeypatch, tmp_path):
        (tmp_path / "src-3").mkdir()
        source = CodeSource(id="src-3", name="z", clone_path=str(tmp_path / "src-3"))
        monkeypatch.setattr(source_paths, "CODE_SOURCES_BASE", tmp_path)
        purge = AsyncMock()

        async def fake_delete_source(_source_id):
            return True

        monkeypatch.setattr(source_storage, "delete_source", fake_delete_source)
        monkeypatch.setattr(source_service, "_purge_source_index", AsyncMock())
        monkeypatch.setattr(source_service, "_purge_source_graph", purge)
        monkeypatch.setattr(source_service, "_propose_run_record_removal", AsyncMock())

        assert await source_service.delete_source_and_cleanup("src-3", source=source) is True

        purge.assert_awaited_once_with("src-3", "z")

    @pytest.mark.asyncio
    async def test_a_failed_source_delete_keeps_the_graph(self, monkeypatch, tmp_path):
        (tmp_path / "src-4").mkdir()
        source = CodeSource(id="src-4", name="z", clone_path=str(tmp_path / "src-4"))
        monkeypatch.setattr(source_paths, "CODE_SOURCES_BASE", tmp_path)
        purge = AsyncMock()

        async def fake_delete_source(_source_id):
            return False

        monkeypatch.setattr(source_storage, "delete_source", fake_delete_source)
        monkeypatch.setattr(source_service, "_purge_source_index", AsyncMock())
        monkeypatch.setattr(source_service, "_purge_source_graph", purge)
        monkeypatch.setattr(source_service, "_propose_run_record_removal", AsyncMock())

        assert await source_service.delete_source_and_cleanup("src-4", source=source) is False

        purge.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_failed_purge_is_logged_at_error_and_proposed_for_removal(self, monkeypatch, caplog):
        import services.source_code_graph_cleanup_proposals as proposals

        propose = AsyncMock()
        monkeypatch.setattr(proposals, "propose_graph_removal_logged", propose)
        self._use(monkeypatch, RuntimeError("store down"))

        with caplog.at_level("ERROR"):
            await source_service._purge_source_graph("src-a", "Atlas")

        propose.assert_awaited_once_with("src-a", "Atlas")
        assert any(r.levelname == "ERROR" and "src-a" in r.getMessage() for r in caplog.records)

    @pytest.mark.asyncio
    async def test_a_stalled_purge_is_abandoned_and_proposed_for_removal(self, monkeypatch):
        import services.source_code_graph_cleanup_proposals as proposals

        async def stall(_source_id):
            await asyncio.sleep(30)

        propose = AsyncMock()
        monkeypatch.setattr(proposals, "propose_graph_removal_logged", propose)
        monkeypatch.setattr(source_service, "_delete_graph_records", stall)
        monkeypatch.setattr(source_service, "SOURCE_GRAPH_PURGE_TIMEOUT_SECONDS", 0.01)

        await source_service._purge_source_graph("src-a", "Atlas")

        propose.assert_awaited_once_with("src-a", "Atlas")

    @pytest.mark.asyncio
    async def test_a_cancelled_delete_request_does_not_drop_the_cleanup(self, monkeypatch):
        """The route deadline cancels the caller after the record is gone; a retry would find nothing (#23514)."""
        source = CodeSource(name="z")
        started, release, done = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def slow_purge(_source_id, _name):
            started.set()
            await release.wait()
            done.set()

        monkeypatch.setattr(source_storage, "delete_source", AsyncMock(return_value=True))
        monkeypatch.setattr(source_service, "_purge_source_index", AsyncMock())
        monkeypatch.setattr(source_service, "_purge_source_graph", slow_purge)
        monkeypatch.setattr(source_service, "_propose_run_record_removal", AsyncMock())

        request = asyncio.create_task(source_service.delete_source_and_cleanup("src-5", source=source))
        await started.wait()
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        release.set()

        await asyncio.wait_for(done.wait(), timeout=1)


class TestShutdownDrainsSourceCleanups:
    """A restart mid-purge must not drop the cleanup, and must not hang on it (#23514)."""

    @staticmethod
    def _cleanup(coro):
        return fire_and_forget(coro, name="source-delete-cleanup-src-9")

    @pytest.mark.asyncio
    async def test_it_waits_for_a_running_cleanup(self):
        done = []

        async def work():
            await asyncio.sleep(0.01)
            done.append(True)

        self._cleanup(work())
        await source_service.drain_source_cleanups()

        assert done == [True]

    @pytest.mark.asyncio
    async def test_the_wait_is_bounded_and_names_what_is_left(self, monkeypatch):
        monkeypatch.setattr(source_service, "SOURCE_CLEANUP_DRAIN_TIMEOUT_SECONDS", 0.01)
        task = self._cleanup(asyncio.sleep(30))

        with pytest.raises(TimeoutError, match="source-delete-cleanup-src-9"):
            await source_service.drain_source_cleanups()

        assert not task.done()
        task.cancel()


def _index_client(collection=None, error=None) -> AsyncMock:
    """A ``get_async_default_client`` whose client returns *collection*, or whose lookup raises *error*."""
    client = MagicMock()
    client.get_collection_or_none = AsyncMock(return_value=collection, side_effect=error)
    client.list_collections = AsyncMock(return_value=[])
    return AsyncMock(return_value=client)


async def _delete_with_index(monkeypatch, factory) -> tuple[bool, CodeSource, AsyncMock]:
    """Delete a clone-less source with *factory* as the index client; returns (ok, source, delete_source)."""
    source = CodeSource(name="idx")
    delete = AsyncMock(return_value=True)
    monkeypatch.setattr(storage, "get_async_default_client", factory)
    monkeypatch.setattr("knowledge.backends.get_async_default_client", factory)  # the purge of its own collections
    monkeypatch.setattr(source_storage, "delete_source", delete)
    monkeypatch.setattr(source_service, "save_source", AsyncMock(return_value=True))
    monkeypatch.setattr(source_service, "_clean_up_after_delete", AsyncMock())
    ok = await source_service.delete_source_and_cleanup(source.id, source=source)
    return ok, source, delete


def _failing_collection() -> MagicMock:
    collection = MagicMock()
    collection.get = AsyncMock(side_effect=RuntimeError("secret detail"))
    return collection


class TestDeleteSourceAndCleanupReportsAFailedIndexPurge:
    """#22642: a source whose documents may survive is not deleted."""

    @pytest.mark.parametrize(
        "factory",
        [
            _index_client(collection=_failing_collection()),
            _index_client(error=ConnectionError("secret detail")),
            AsyncMock(side_effect=ConnectionError("secret detail")),
        ],
        ids=["purge-fails", "lookup-unreachable", "client-unreachable"],
    )
    @pytest.mark.asyncio
    async def test_the_record_is_kept_cleanup_failed(self, monkeypatch, factory):
        ok, source, delete = await _delete_with_index(monkeypatch, factory)

        assert ok is False
        delete.assert_not_awaited()
        source_service.save_source.assert_awaited_once_with(source)
        source_service._clean_up_after_delete.assert_not_called()
        assert source.status == SourceStatus.CLEANUP_FAILED
        assert source.error_message == "Search index removal failed; see server logs for the reason."

    @pytest.mark.parametrize(
        "factory",
        [_index_client(collection=None), AsyncMock(side_effect=ModuleNotFoundError(name="chromadb"))],
        ids=["no-collection", "chromadb-not-installed"],
    )
    @pytest.mark.asyncio
    async def test_with_nothing_to_purge_the_source_is_deleted(self, monkeypatch, factory):
        ok, source, delete = await _delete_with_index(monkeypatch, factory)

        assert ok is True
        delete.assert_awaited_once_with(source.id)
