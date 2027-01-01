# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A backup or an export of facts that cannot be read fails (#24142).

The failed read came back as an empty list, so the backup was written with 0 facts and reported as made.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from knowledge import fact_stream
from knowledge.adapters.okf_adapter import OKFAdapter
from knowledge.backup_export_quarantine_19163_test import _KB

_EARLIER = "an earlier file"


def _earlier(path: Path) -> Path:
    path.write_text(_EARLIER, encoding="utf-8")
    return path


def _text(path: str | Path) -> str:
    return Path(path).read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def audit(monkeypatch) -> AsyncMock:
    written = AsyncMock(return_value=True)
    monkeypatch.setattr("knowledge.quarantine.audit_quarantine_read", written)
    return written


def _fails_at_the_start(kb: _KB) -> MagicMock:
    async def _scan_iter(match=None, count=None):
        raise ConnectionError("gone")
        yield  # makes this an async generator, as the real scan is

    client = MagicMock()
    client.scan_iter = _scan_iter
    return client


def _fails_in_the_middle(kb: _KB) -> MagicMock:
    """The first batch of one fact is read, the second one is not."""
    client, batches = _KB.redis(kb), []
    whole = client.pipeline

    def _pipeline():
        batches.append(True)
        pipe = whole()
        if len(batches) == 2:
            pipe.execute = AsyncMock(side_effect=ConnectionError("gone"))
        return pipe

    client.pipeline = _pipeline
    return client


@pytest.fixture(params=[_fails_at_the_start, _fails_in_the_middle])
def unreadable(request, monkeypatch) -> _KB:
    monkeypatch.setattr(fact_stream, "FACT_SCAN_BATCH_SIZE", 1)
    kb = _KB()
    client = request.param(kb)
    monkeypatch.setattr(kb, "redis", lambda: client)
    return kb


async def test_the_backup_fails_and_leaves_the_files_as_they_are(unreadable: _KB, tmp_path: Path) -> None:
    earlier = _earlier(tmp_path / "kb_backup_earlier.json")

    result = await unreadable.create_backup(backup_dir=str(tmp_path), compression=False)

    assert result["status"] == "error" and "gone" not in result["message"]
    assert [one.name for one in tmp_path.iterdir()] == [earlier.name]
    assert _text(earlier) == _EARLIER


async def test_the_export_answers_with_an_error(unreadable: _KB) -> None:
    result = await unreadable.export_facts()
    assert result["status"] == "error" and "data" not in result


async def test_the_export_of_chosen_facts_answers_with_an_error_too() -> None:
    kb = _KB()
    kb.redis_client = MagicMock()
    kb.redis_client.hgetall.side_effect = [{b"content": b"one"}, ConnectionError("gone")]
    result = await kb.export_facts(fact_ids=["f0", "f1"])
    assert result["status"] == "error" and "data" not in result


async def test_a_damaged_fact_does_not_keep_the_others_from_an_export() -> None:
    kb = _KB()
    kb.redis_client = MagicMock()
    kb.redis_client.hgetall.side_effect = [{b"content": b"one", b"metadata": b"{"}, {b"content": b"two"}, {}]
    assert [fact["fact_id"] for fact in await kb._get_facts_by_ids(["f0", "f1", "gone"])] == ["f1"]


async def test_the_export_of_all_data_keeps_the_earlier_file(unreadable: _KB, tmp_path: Path) -> None:
    earlier = _earlier(tmp_path / "facts.json")

    assert (await unreadable.export_all_data(str(tmp_path)))["status"] == "error"

    assert _text(earlier) == _EARLIER


async def test_the_export_to_a_bundle_raises_and_writes_nothing(unreadable: _KB, tmp_path: Path) -> None:
    with pytest.raises(ConnectionError):
        await OKFAdapter(unreadable).export_from_kb(str(tmp_path))
    assert list(tmp_path.iterdir()) == []


async def test_an_empty_knowledge_base_gives_a_valid_backup(tmp_path: Path) -> None:
    kb = _KB()
    kb._rows = {}

    result = await kb.create_backup(backup_dir=str(tmp_path), compression=False)

    assert (result["status"], result["facts_count"]) == ("success", 0)
    assert json.loads(_text(result["backup_file"]))["facts"] == []
