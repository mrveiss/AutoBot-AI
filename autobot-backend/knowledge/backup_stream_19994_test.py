# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#19994: a backup with vectors is written in chunks, and restore reads the old form and the new."""

from __future__ import annotations

import asyncio
import gzip
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from knowledge import backup_stream, bulk
from knowledge.bulk import BulkOperationsMixin

_VECTOR = {"embedding": [0.5, 0.25], "embedding_model": "m"}


class _KB(BulkOperationsMixin):
    def __init__(self, fail: bool = False, fail_call: int = 0, without: tuple = ()) -> None:
        self.vector_store = object()
        self.fail, self.fail_call, self.without = fail, fail_call, without
        self.asked: list[int] = []

    async def _fetch_embeddings_from_vector_store(self, fact_ids):
        self.asked.append(len(fact_ids))
        if self.fail or len(self.asked) == self.fail_call:
            raise RuntimeError("store down")
        return {fact_id: _VECTOR for fact_id in fact_ids if fact_id not in self.without}


def _doc(count: int, embeddings: bool = True) -> dict:
    return {
        "version": "1.0",
        "description": 'quote " and é',
        "include_embeddings": embeddings,
        "facts_count": count,
        "facts": [{"fact_id": f"f{i}", "content": f"c{i}"} for i in range(count)],
    }


@pytest.fixture
def small_batches(monkeypatch):
    monkeypatch.setattr(backup_stream, "EXPORT_BATCH_SIZE", 2)


@pytest.mark.parametrize(("compression", "name"), [(True, "b.jsongz"), (False, "b.json")])
async def test_it_reads_back_whole_with_each_vector(tmp_path: Path, small_batches, compression: bool, name: str):
    kb, path = _KB(), str(tmp_path / name)
    await backup_stream.write_backup(kb, path, _doc(5), compression)
    back = await kb._read_backup_file(path)
    assert back == {**_doc(5), "facts": [{**f, **_VECTOR} for f in _doc(5)["facts"]], "embeddings_count": 5}
    assert kb.asked == [2, 2, 1]


async def test_no_write_holds_more_than_one_batch_of_vectors(tmp_path: Path, small_batches, monkeypatch):
    writes: list[str] = []
    real = backup_stream._open_for_write

    def _recording(path, compression):
        out = real(path, compression)
        original = out.write
        out.write = lambda text: (writes.append(text), original(text))[1]
        return out

    monkeypatch.setattr(backup_stream, "_open_for_write", _recording)
    await backup_stream.write_backup(_KB(), str(tmp_path / "b.json"), _doc(5), False)
    counts = [w.count('"embedding":') for w in writes]
    assert sum(counts) == 5 and max(counts) <= 2


async def test_the_facts_given_do_not_keep_the_vectors(tmp_path: Path, small_batches):
    doc = _doc(3)
    await backup_stream.write_backup(_KB(), str(tmp_path / "b.json"), doc, False)
    assert all("embedding" not in fact for fact in doc["facts"])


async def test_the_file_is_durable_before_its_name_and_the_name_after(tmp_path: Path, monkeypatch):
    path, events = tmp_path / "b.jsongz", []
    real_replace = backup_stream.os.replace
    monkeypatch.setattr(backup_stream, "_fsync_path", lambda target: events.append(("fsync", target)))

    def _replace(src, dst):
        events.append(("replace", dst))
        real_replace(src, dst)

    monkeypatch.setattr(backup_stream.os, "replace", _replace)
    await backup_stream.write_backup(_KB(), str(path), _doc(1), True)
    assert events == [("fsync", f"{path}.partial"), ("replace", str(path)), ("fsync", str(tmp_path))]


async def test_a_gzip_backup_has_its_trailer_at_its_final_name(tmp_path: Path):
    path = tmp_path / "b.jsongz"
    await backup_stream.write_backup(_KB(), str(path), _doc(1), True)
    assert (await _KB()._read_backup_file(str(path)))["facts_count"] == 1  # a missing trailer raises EOFError


async def test_no_embeddings_asks_the_store_nothing(tmp_path: Path):
    kb, path = _KB(), str(tmp_path / "b.json")
    await backup_stream.write_backup(kb, path, _doc(2, embeddings=False), False)
    assert kb.asked == [] and (await kb._read_backup_file(path))["facts"] == _doc(2)["facts"]


async def test_no_facts_is_still_a_valid_document(tmp_path: Path):
    kb, path = _KB(), str(tmp_path / "b.json")
    await backup_stream.write_backup(kb, path, _doc(0), False)
    assert (await kb._read_backup_file(path))["facts"] == []


async def test_a_store_failure_keeps_the_facts_as_before(tmp_path: Path):
    kb, path = _KB(fail=True), str(tmp_path / "b.json")
    await backup_stream.write_backup(kb, path, _doc(2), False)
    assert (await kb._read_backup_file(path))["facts"] == _doc(2)["facts"]


async def test_a_failed_write_leaves_neither_file(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(backup_stream.json, "dumps", _raises)
    with pytest.raises(ValueError):
        await backup_stream.write_backup(_KB(), str(tmp_path / "b.json"), _doc(1), False)
    assert list(tmp_path.iterdir()) == []


def _raises(*_args, **_kwargs):
    raise ValueError("cannot encode")


def _write_old_form(path: Path, compression: bool) -> None:
    text = json.dumps({**_doc(1), "facts": [{"fact_id": "f0", **_VECTOR}]}, ensure_ascii=False, indent=2)
    if compression:
        with gzip.open(path, "wt", encoding="utf-8") as out:
            out.write(text)
    else:
        path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize(("compression", "name"), [(True, "old.jsongz"), (False, "old.json")])
async def test_restore_reads_a_backup_in_the_old_form(tmp_path: Path, compression: bool, name: str):
    _write_old_form(tmp_path / name, compression)
    assert (await _KB()._read_backup_file(str(tmp_path / name)))["facts"][0]["embedding"] == [0.5, 0.25]


def _no_store() -> _KB:
    kb = _KB()
    kb.vector_store = None
    return kb


@pytest.mark.parametrize(
    ("kb", "embedded"),
    [(_KB(), 5), (_KB(fail_call=2), 3), (_KB(without=("f4",)), 4), (_KB(fail=True), 0), (_no_store(), 0)],
    ids=["all", "one batch fails", "one has none", "every batch fails", "no vector store"],
)
async def test_a_backup_says_how_many_facts_have_their_embedding(
    tmp_path: Path, small_batches, monkeypatch, kb: _KB, embedded: int
):
    """#24132: it said that the embeddings are in the file, also when they could not be read."""

    async def _facts(_kb, _actor):
        return _doc(5)["facts"]

    logged: list[str] = []
    monkeypatch.setattr(bulk, "read_every_fact", _facts)
    monkeypatch.setattr(bulk.logger, "warning", lambda line, *values: logged.append(line % values))
    made = await kb.create_backup(str(tmp_path), include_metadata=False)
    back = await kb._read_backup_file(made["backup_file"])
    checked = kb._build_dry_run_response(back)

    assert (made["status"], made["facts_count"], made["embeddings_count"]) == ("success", 5, embedded)
    assert len(back["facts"]) == 5 and back["embeddings_count"] == embedded
    assert (checked["embeddings_count"], checked["has_embeddings"]) == (embedded, embedded > 0)
    assert [f"{embedded} of them" in line for line in logged] == ([True] if embedded < 5 else [])


async def test_an_empty_embedding_counts_as_none_when_written_and_when_checked(tmp_path: Path, monkeypatch):
    """#24142: the backup counted it, and the check before a restore did not."""

    async def _empty(_fact_ids):
        return {"f0": _VECTOR, "f1": {"embedding": [], "embedding_model": "m"}}

    kb, path = _KB(), str(tmp_path / "b.json")
    monkeypatch.setattr(kb, "_fetch_embeddings_from_vector_store", _empty)

    assert await backup_stream.write_backup(kb, path, _doc(2), False) == 1
    assert kb._build_dry_run_response(await kb._read_backup_file(path))["embeddings_count"] == 1


async def test_a_backup_without_embeddings_misses_none(tmp_path: Path, monkeypatch):
    async def _facts(_kb, _actor):
        return _doc(1)["facts"]

    def _unexpected(*args):
        raise AssertionError(args)

    monkeypatch.setattr(bulk, "read_every_fact", _facts)
    monkeypatch.setattr(bulk.logger, "warning", _unexpected)
    made = await _KB().create_backup(str(tmp_path), include_embeddings=False, include_metadata=False)

    assert (made["status"], made["include_embeddings"], made["embeddings_count"]) == ("success", False, 0)


async def test_two_backups_in_the_same_second_are_two_readable_files(tmp_path: Path, monkeypatch):
    """They had one name, so both wrote into one file and one of them failed (#24082)."""

    class _OneSecond(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 28, 2, tzinfo=timezone.utc)

    async def _facts(_kb, _actor):
        return _doc(5)["facts"]

    monkeypatch.setattr(bulk, "datetime", _OneSecond)
    monkeypatch.setattr(bulk, "read_every_fact", _facts)
    kb = _KB()
    made = await asyncio.gather(*(kb.create_backup(str(tmp_path), include_metadata=False) for _ in range(2)))

    assert [one["status"] for one in made] == ["success", "success"]
    files = {one["backup_file"] for one in made}
    assert {Path(one).name for one in files} == {one.name for one in tmp_path.iterdir()} and len(files) == 2
    for one in files:
        assert len((await kb._read_backup_file(one))["facts"]) == 5
