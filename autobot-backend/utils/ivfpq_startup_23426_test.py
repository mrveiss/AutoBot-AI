# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23426: the IVFPQ build never runs inside ``initialize``, reads only bounded pages, persists, skips the code graph."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

from autobot_shared.ssot_config import config as ssot_config
from utils import gpu_vector_search, ivfpq_startup
from utils.faiss_ivfpq_builder import FAISSIVFPQBuilder
from utils.gpu_vector_search import GPUVectorIndex, HybridVectorSearch, VectorSearchConfig

DIM = 64


class _Col:
    """A Chroma-like collection that refuses any read without ``limit`` and ``offset``."""

    def __init__(self, total):
        self.total = total
        self.calls = []

    def count(self):
        return self.total

    def get(self, **kwargs):
        self.calls.append(kwargs)
        assert kwargs.get("limit") is not None and kwargs.get("offset") is not None, "unbounded collection.get"
        lo, hi = kwargs["offset"], min(self.total, kwargs["offset"] + kwargs["limit"])
        return {"ids": [f"id{i}" for i in range(lo, hi)], "embeddings": np.ones((max(hi - lo, 0), DIM)).tolist()}


class _Client:
    def __init__(self, cols):
        self.cols = cols
        self.opened = []

    def list_collections(self):
        return [SimpleNamespace(name=n) for n in self.cols]

    def get_collection(self, name):
        self.opened.append(name)
        return self.cols[name]


class _FakeBuilder(FAISSIVFPQBuilder):
    """The real ``load_verified`` over a fake disk: ``store`` maps collection -> (ntotal, ids sidecar or None)."""

    store: dict = {}

    async def load(self):
        entry = self.store.get(self.collection_name)
        return SimpleNamespace(ntotal=entry[0]) if entry else None

    async def _index_fingerprint(self):
        """A stored entry stands for a persisted index file; ``load_verified`` fingerprints it before loading."""
        return [0, 0, 0] if self.store.get(self.collection_name) else None

    async def load_ids(self, index_fingerprint=None):
        entry = self.store.get(self.collection_name)
        return entry[1] if entry else None

    async def train_and_build_paged(self, open_pages, open_sample=None):
        if open_sample is not None:
            async for _ in open_sample():
                pass
        ids = []
        async for page in open_pages():
            ids += page["ids"]
        self.store[self.collection_name] = (len(ids), ids)
        return SimpleNamespace(ntotal=len(ids))


@pytest.fixture
def search(monkeypatch):
    _FakeBuilder.store = {}
    monkeypatch.setattr("utils.faiss_ivfpq_builder.FAISSIVFPQBuilder", _FakeBuilder)
    monkeypatch.setattr(ivfpq_startup, "EMBEDDING_PAGE_SIZE", 10)
    monkeypatch.setattr(ivfpq_startup, "_excluded_collection_names", lambda: frozenset({"code_graph"}))
    cols = {"kb": _Col(25), "tiny": _Col(2), "code_graph": _Col(50)}
    client = _Client(cols)
    config = VectorSearchConfig(embedding_dim=DIM, ivfpq_min_vectors=3, ivfpq_index_dir="unused")
    return HybridVectorSearch(chromadb_client=client, config=config), cols, client


def test_initialize_makes_no_chromadb_call_at_all():
    client = MagicMock()
    hybrid = HybridVectorSearch(chromadb_client=client, config=VectorSearchConfig(embedding_dim=DIM))
    with patch.object(GPUVectorIndex, "initialize", AsyncMock(return_value=False)):
        assert asyncio.run(hybrid.initialize()) is True
    assert client.mock_calls == [], "initialize must not list, open or read any collection"
    assert hybrid._ivfpq_indexes == {}


def test_the_build_issues_only_limited_reads_and_never_opens_the_code_graph(search):
    hybrid, cols, client = search
    asyncio.run(ivfpq_startup.build_ivfpq_indexes(hybrid))
    assert "code_graph" not in client.opened and cols["code_graph"].calls == []
    assert cols["tiny"].calls == [], "a collection below ivfpq_min_vectors is never read"
    offsets = [c["offset"] for c in cols["kb"].calls]
    assert offsets[:3] == [0, 8, 15], "the training sample is read at evenly spaced offsets across the collection"
    assert offsets[3:] == [0, 10, 20], "the add pass pages the whole collection"
    assert all(c["limit"] == 10 and c["include"] == ["embeddings"] for c in cols["kb"].calls)
    assert {name: idx.ntotal for name, idx in hybrid._ivfpq_indexes.items()} == {"kb": 25}


def test_a_failed_collection_is_returned_and_a_retry_rebuilds_only_it(search, monkeypatch):
    hybrid, cols, _ = search
    cols["other"] = _Col(12)
    original, healthy = _FakeBuilder.train_and_build_paged, []

    async def fail_kb_once(self, open_pages, open_sample=None):
        if self.collection_name == "kb" and not healthy:
            raise OSError("chroma read timed out")
        return await original(self, open_pages, open_sample)

    monkeypatch.setattr(_FakeBuilder, "train_and_build_paged", fail_kb_once)
    assert asyncio.run(ivfpq_startup.build_ivfpq_indexes(hybrid)) == ["kb"]
    assert set(hybrid._ivfpq_indexes) == {"other"}
    other_reads = len(cols["other"].calls)
    healthy.append(True)
    assert asyncio.run(ivfpq_startup.build_ivfpq_indexes(hybrid)) == []
    assert len(cols["other"].calls) == other_reads, "the verified collection is loaded, not rebuilt"
    assert set(hybrid._ivfpq_indexes) == {"kb", "other"}


def test_nothing_to_build_is_skipped_not_failed_so_no_retry_rereads_it(search, monkeypatch):
    hybrid, cols, _ = search

    async def empty_sample(self, open_pages, open_sample=None):
        return None

    monkeypatch.setattr(_FakeBuilder, "train_and_build_paged", empty_sample)
    assert asyncio.run(ivfpq_startup.build_ivfpq_indexes(hybrid)) == []
    assert hybrid._ivfpq_indexes == {}


def test_contrast_a_build_error_is_failed_so_the_retry_covers_it(search, monkeypatch):
    hybrid, _, _ = search

    async def broken(self, open_pages, open_sample=None):
        raise ValueError("dimension mismatch")

    monkeypatch.setattr(_FakeBuilder, "train_and_build_paged", broken)
    assert asyncio.run(ivfpq_startup.build_ivfpq_indexes(hybrid)) == ["kb"]


def test_a_build_that_raises_is_reported_failed_not_swallowed(search, monkeypatch):
    hybrid, _, _ = search
    monkeypatch.setattr(ivfpq_startup, "_build_one", AsyncMock(side_effect=OSError("disk")))
    assert sorted(asyncio.run(ivfpq_startup.build_ivfpq_indexes(hybrid))) == ["kb", "tiny"]


def test_a_second_run_loads_from_disk_with_zero_embedding_reads(search):
    hybrid, cols, _ = search
    asyncio.run(ivfpq_startup.build_ivfpq_indexes(hybrid))
    cols["kb"].calls.clear()
    second = HybridVectorSearch(chromadb_client=hybrid.chromadb, config=hybrid.config)
    asyncio.run(ivfpq_startup.build_ivfpq_indexes(second))
    assert cols["kb"].calls == []
    assert second._ivfpq_indexes["kb"].ntotal == 25


def _kb_reads_after(search_fixture, entry):
    """Run the build with ``entry`` already on the fake disk; return the number of kb collection reads."""
    hybrid, cols, _ = search_fixture
    if entry is not None:
        _FakeBuilder.store["kb"] = entry
    asyncio.run(ivfpq_startup.build_ivfpq_indexes(hybrid))
    return len(cols["kb"].calls)


def test_a_consistent_persisted_index_is_loaded_with_zero_embedding_reads(search):
    assert _kb_reads_after(search, (25, [f"id{i}" for i in range(25)])) == 0


def test_a_torn_pair_is_rebuilt_ntotal_and_sidecar_disagree(search):
    assert _kb_reads_after(search, (25, [f"id{i}" for i in range(20)])) > 0


def test_an_index_with_no_sidecar_is_rebuilt(search):
    assert _kb_reads_after(search, (25, None)) > 0


def test_a_stale_index_far_from_the_live_count_is_rebuilt(search):
    assert _kb_reads_after(search, (10, [f"id{i}" for i in range(10)])) > 0


def test_a_corrupt_sidecar_is_rebuilt_not_raised(search, monkeypatch):
    async def corrupt(self, index_fingerprint=None):
        raise ValueError("bad json")

    monkeypatch.setattr(_FakeBuilder, "load_ids", corrupt)
    assert _kb_reads_after(search, (25, [])) > 0


def test_a_count_within_the_tolerance_still_loads(monkeypatch):
    monkeypatch.setattr("utils.faiss_ivfpq_builder.IVFPQ_COUNT_TOLERANCE_PCT", 10)
    builder = _FakeBuilder(dim=DIM, index_dir="unused", collection_name="kb")
    _FakeBuilder.store["kb"] = (100, [f"id{i}" for i in range(100)])
    assert asyncio.run(builder.load_verified(105)) is not None
    assert asyncio.run(builder.load_verified(200)) is None


def test_each_atomic_write_uses_its_own_temp_name_and_cleans_up_on_failure(tmp_path):
    from utils.faiss_ivfpq_builder import _atomic_write

    target = tmp_path / "kb.index"
    temps = []

    def write(tmp):
        temps.append(tmp.name)
        tmp.write_text("data", encoding="utf-8")

    _atomic_write(target, write)
    _atomic_write(target, write)
    assert len(set(temps)) == 2, "two writers must never share a temp file"
    assert target.read_text(encoding="utf-8") == "data"

    def boom(tmp):
        tmp.write_text("partial", encoding="utf-8")
        raise OSError("disk full")

    with pytest.raises(OSError):
        _atomic_write(target, boom)
    assert target.read_text(encoding="utf-8") == "data", "a failed write must not replace the good file"
    assert [p.name for p in tmp_path.iterdir()] == ["kb.index"], "no temp file left behind"


def test_the_default_index_dir_follows_the_ssot_data_path():
    """Equality only: the data root may legitimately live under a temp dir (the repo-wide isolation fixture)."""
    assert VectorSearchConfig().ivfpq_index_dir == str(ssot_config.path.data_path / "faiss_indexes")


def test_an_ids_sidecar_is_trusted_only_for_the_index_file_it_was_built_with(tmp_path):
    """Two workers finishing in crossed order leave an index and a sidecar of different builds: reject the pair."""
    from utils.faiss_ivfpq_builder import FAISSIVFPQBuilder, _atomic_write

    builder = FAISSIVFPQBuilder(dim=DIM, index_dir=str(tmp_path), collection_name="kb")
    path = builder._index_path()
    fp_a = _atomic_write(path, lambda tmp: tmp.write_bytes(b"index A"))
    builder._persist_ids_sync(["a1", "a2"], fp_a)
    assert asyncio.run(builder.load_ids()) == ["a1", "a2"]
    _atomic_write(path, lambda tmp: tmp.write_bytes(b"index B, same row count"))
    assert asyncio.run(builder.load_ids()) is None


def test_an_old_format_ids_sidecar_is_not_trusted_and_does_not_crash(tmp_path):
    """A bare list of ids names no index file: ``load_ids`` is None, so ``load_verified`` rebuilds."""
    from utils.faiss_ivfpq_builder import FAISSIVFPQBuilder

    builder = FAISSIVFPQBuilder(dim=DIM, index_dir=str(tmp_path), collection_name="kb")
    builder._index_path().write_bytes(b"index")
    builder._ids_path().write_text('["a1", "a2"]', encoding="utf-8")
    assert asyncio.run(builder.load_ids()) is None


def test_a_sidecar_record_without_ids_is_rebuilt_not_raised(tmp_path):
    from utils.faiss_ivfpq_builder import FAISSIVFPQBuilder, _atomic_write

    builder = FAISSIVFPQBuilder(dim=DIM, index_dir=str(tmp_path), collection_name="kb")
    fingerprint = _atomic_write(builder._index_path(), lambda tmp: tmp.write_bytes(b"index"))
    for body in ({"index": fingerprint}, {"index": fingerprint, "ids": "not-a-list"}):
        builder._ids_path().write_text(json.dumps(body), encoding="utf-8")
        assert asyncio.run(builder.load_ids()) is None


def _publish_build(builder, index_bytes, ids):
    """Write an index file and the ids sidecar bound to it (blocking; run in a thread from async code)."""
    from utils.faiss_ivfpq_builder import _atomic_write

    fingerprint = _atomic_write(builder._index_path(), lambda tmp: tmp.write_bytes(index_bytes))
    builder._persist_ids_sync(ids, fingerprint)


def test_load_verified_pairs_the_sidecar_with_the_index_it_fingerprinted_before_loading(tmp_path):
    """An index replaced between the fingerprint and ``load()`` must not be paired with the new build's ids."""
    from utils.faiss_ivfpq_builder import FAISSIVFPQBuilder, _atomic_write

    class _Replaced(FAISSIVFPQBuilder):
        async def load(self):
            await asyncio.to_thread(_publish_build, self, b"index B", ["b1", "b2"])
            return SimpleNamespace(ntotal=2)

    builder = _Replaced(dim=DIM, index_dir=str(tmp_path), collection_name="kb")
    fp_a = _atomic_write(builder._index_path(), lambda tmp: tmp.write_bytes(b"index A"))
    builder._persist_ids_sync(["a1", "a2"], fp_a)
    assert asyncio.run(builder.load_verified(2)) is None


def test_an_index_that_appears_after_the_fingerprint_is_never_paired(tmp_path):
    """No index file when ``load_verified`` looked: a build published before ``load()`` is not trusted."""
    from utils.faiss_ivfpq_builder import FAISSIVFPQBuilder

    class _Appeared(FAISSIVFPQBuilder):
        loads = 0

        async def _index_fingerprint(self):
            fingerprint = await super()._index_fingerprint()  # no file yet: None
            if self.loads == 0 and not self._ids_path().exists():
                await asyncio.to_thread(_publish_build, self, b"index B", ["b1", "b2"])  # B lands right after
            return fingerprint

        async def load(self):
            type(self).loads += 1
            return SimpleNamespace(ntotal=2)

    builder = _Appeared(dim=DIM, index_dir=str(tmp_path), collection_name="kb")
    assert asyncio.run(builder.load_verified(2)) is None
    assert _Appeared.loads == 0, "with no index when it looked, load_verified never loads one that appeared later"
    assert asyncio.run(builder.load_ids(None)) is None, "a given None matches no sidecar"
    assert asyncio.run(builder.load_ids()) == ["b1", "b2"], "the default still reads the file on disk"


def test_sync_from_chromadb_pages_the_embeddings(monkeypatch):
    col = _Col(25)
    hybrid = HybridVectorSearch(chromadb_client=_Client({"c": col}), config=VectorSearchConfig(embedding_dim=DIM))
    monkeypatch.setattr(gpu_vector_search, "EMBEDDING_PAGE_SIZE", 10)
    add = AsyncMock(side_effect=lambda vectors, ids, normalize: len(ids))
    monkeypatch.setattr(hybrid.gpu_index, "add_vectors", add)
    assert asyncio.run(hybrid.sync_from_chromadb("c")) == 25
    assert add.await_count == 3
    assert all(c["limit"] == 10 for c in col.calls)


def test_a_failed_sync_raises_and_a_retry_never_adds_the_prefix_twice(monkeypatch):
    col = _Col(25)
    real_get, outage = col.get, {"on": True}

    def flaky_get(**kwargs):
        if outage["on"] and kwargs["offset"] == 10:
            raise ConnectionError("chroma went away")
        return real_get(**kwargs)

    col.get = flaky_get
    hybrid = HybridVectorSearch(chromadb_client=_Client({"c": col}), config=VectorSearchConfig(embedding_dim=DIM))
    monkeypatch.setattr(gpu_vector_search, "EMBEDDING_PAGE_SIZE", 10)

    async def fake_add(vectors, ids, normalize):
        hybrid.gpu_index.reverse_id_map.update({doc_id: len(hybrid.gpu_index.reverse_id_map) for doc_id in ids})
        return len(ids)

    add = AsyncMock(side_effect=fake_add)
    monkeypatch.setattr(hybrid.gpu_index, "add_vectors", add)
    with pytest.raises(ConnectionError):
        asyncio.run(hybrid.sync_from_chromadb("c"))
    assert add.await_count == 1, "the first page was added before the failure"
    outage["on"] = False
    assert asyncio.run(hybrid.sync_from_chromadb("c")) == 15
    added_ids = [i for call in add.await_args_list for i in call.args[1]]
    assert sorted(added_ids) == sorted(f"id{i}" for i in range(25)), "every id added exactly once"


def test_sync_from_chromadb_of_an_empty_collection_adds_nothing(monkeypatch):
    hybrid = HybridVectorSearch(chromadb_client=_Client({"c": _Col(0)}), config=VectorSearchConfig(embedding_dim=DIM))
    add = AsyncMock()
    monkeypatch.setattr(hybrid.gpu_index, "add_vectors", add)
    assert asyncio.run(hybrid.sync_from_chromadb("c")) == 0
    add.assert_not_awaited()


class TestRealBuilderPagedBuildPersistsAndReloads:
    """Needs faiss: trains on a bounded sample, adds page by page, persists index + ids, reloads with no reads."""

    @pytest.fixture(autouse=True)
    def _small_index(self, monkeypatch):
        pytest.importorskip("faiss", reason="faiss not installed")
        for name, value in (
            ("IVFPQ_NLIST", 8),
            ("IVFPQ_M_PQ", 8),
            ("IVFPQ_NBITS", 8),
            ("IVFPQ_NPROBE", 4),
            ("IVFPQ_TRAIN_SAMPLE", 300),
        ):
            monkeypatch.setattr(f"utils.faiss_ivfpq_builder.{name}", value)

    def test_build_persist_then_reload_without_any_read(self, tmp_path):
        from utils.faiss_ivfpq_builder import FAISSIVFPQBuilder

        rng = np.random.default_rng(seed=1)
        data = rng.random((700, DIM)).astype(np.float32)
        reads = []

        def get(**kwargs):
            assert kwargs["limit"] is not None and kwargs["offset"] is not None
            reads.append(kwargs["offset"])
            lo, hi = kwargs["offset"], kwargs["offset"] + kwargs["limit"]
            return {"ids": [f"id{i}" for i in range(lo, min(hi, 700))], "embeddings": data[lo:hi]}

        def open_pages():
            from utils.chroma_paging import iter_collection_pages, threaded_read

            return iter_collection_pages(threaded_read(get), page_size=100, include=["embeddings"])

        builder = FAISSIVFPQBuilder(dim=DIM, index_dir=str(tmp_path), collection_name="kb")
        index = asyncio.run(builder.train_and_build_paged(open_pages))
        assert index is not None and index.ntotal == 700
        assert max(reads) <= 700 and all(r % 100 == 0 for r in reads)
        assert not list(tmp_path.glob("*.tmp")), "temp files are renamed into place, never left behind"
        reads.clear()
        reloaded = asyncio.run(FAISSIVFPQBuilder(dim=DIM, index_dir=str(tmp_path), collection_name="kb").load())
        assert reloaded is not None and reloaded.ntotal == 700
        ids = asyncio.run(builder.load_ids())
        assert ids == [f"id{i}" for i in range(700)]
        assert reads == []
