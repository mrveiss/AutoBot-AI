# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``get_all_facts`` paginates over eligible facts, not raw keys (#20866)."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.fact_key_families import (
    FACT_COLLECTIONS_PREFIX,
    FACT_ORIGIN_SESSION_PREFIX,
    FACT_VERSION_META_PREFIX,
    FACT_VERSIONS_PREFIX,
)
from autobot_shared.ssot_config import config
from knowledge.fact_stream import get_facts_page, is_fact_key, is_retention_exempt
from knowledge.facts import FactsMixin

_RESEARCH = config.research_quarantine_collection


def fake_fact_redis(rows: dict, scanned: list | None = None):
    """A Redis stub: ``scan_iter`` yields the keys of *rows*; a pipeline returns the hashes it was asked for."""

    async def scan_iter(match=None, count=None):
        for key in rows:
            if scanned is not None:
                scanned.append(key)
            yield key

    async def scan(cursor=0, match=None, count=None):
        return 0, list(rows)

    def pipeline():
        queued: list = []
        pipe = MagicMock()
        pipe.hgetall.side_effect = queued.append
        pipe.execute = AsyncMock(side_effect=lambda: [rows[k] for k in queued])
        return pipe

    client = MagicMock()
    client.scan_iter = scan_iter
    client.scan = scan
    client.pipeline = pipeline
    return client


def _row(collection=None) -> dict:
    meta = {"collection": collection} if collection else {}
    return {b"content": b"c", b"metadata": json.dumps(meta).encode()}


class _Store(FactsMixin):
    def __init__(self, rows: dict, scanned: list | None = None) -> None:
        self._redis = fake_fact_redis(rows, scanned)

    def ensure_initialized(self) -> None:
        """No-op."""

    def redis(self):
        return self._redis


def _rows(held: int, good: int) -> dict:
    rows = {"fact:held%02d" % i: _row(_RESEARCH) for i in range(held)}
    rows.update({"fact:good%02d" % i: _row() for i in range(good)})
    return rows


@pytest.mark.asyncio
async def test_quarantined_facts_filling_the_first_window_do_not_eat_the_limit():
    facts = await _Store(_rows(held=5, good=5)).get_all_facts(limit=3)
    assert [f["fact_id"] for f in facts] == ["good00", "good01", "good02"]


@pytest.mark.asyncio
async def test_offset_counts_eligible_facts_not_raw_keys():
    facts = await _Store(_rows(held=5, good=5)).get_all_facts(limit=2, offset=2)
    assert [f["fact_id"] for f in facts] == ["good02", "good03"]


@pytest.mark.asyncio
async def test_limit_none_returns_every_eligible_fact():
    facts = await _Store(_rows(held=3, good=4)).get_all_facts()
    assert len(facts) == 4


@pytest.mark.asyncio
async def test_scan_stops_once_the_page_is_full(monkeypatch):
    monkeypatch.setattr("knowledge.fact_stream.FACT_SCAN_BATCH_SIZE", 2)
    scanned: list = []
    store = _Store({"fact:g%02d" % i: _row() for i in range(50)}, scanned)
    await store.get_all_facts(limit=2)
    assert len(scanned) < 50


#: Real producers' ids: the Claude-memory importer, a connector source id, the external adapter families.
_COLON_IDS = ["claude_memory:u1:slug", "gdrive:conn1:file:/docs/a.md", "ext:feed:42", "stream:s1:7"]
_NON_HASH_PREFIXES = [
    FACT_COLLECTIONS_PREFIX,
    FACT_ORIGIN_SESSION_PREFIX,
    FACT_VERSIONS_PREFIX,
    FACT_VERSION_META_PREFIX,
]


class _HashesOnly(dict):
    """Rows keyed by fact key; reading a non-hash family (Redis WRONGTYPE) fails the whole batch."""

    def __getitem__(self, key):
        if key.startswith(tuple(_NON_HASH_PREFIXES)):
            raise AssertionError("a non-hash fact: key was read as a hash: %s" % key)
        return super().__getitem__(key)


def _mixed_rows() -> dict:
    rows = _HashesOnly({"fact:plain01": _row()})
    rows.update({"fact:" + fid: _row() for fid in _COLON_IDS})
    rows.update({p + "plain01": _row() for p in _NON_HASH_PREFIXES})
    return rows


@pytest.mark.parametrize("fid", _COLON_IDS)
def test_a_fact_with_a_colon_id_is_a_fact_key(fid):
    assert is_fact_key("fact:" + fid) and is_fact_key(("fact:" + fid).encode())


@pytest.mark.parametrize("prefix", _NON_HASH_PREFIXES)
def test_each_non_hash_fact_family_is_not_a_fact_key(prefix):
    assert not is_fact_key(prefix + "abc") and not is_fact_key((prefix + "abc:def").encode())


@pytest.mark.asyncio
async def test_facts_already_stored_under_colon_ids_are_listed_with_their_full_id():
    facts = await _Store(_mixed_rows()).get_all_facts()
    assert sorted(f["fact_id"] for f in facts) == sorted(["plain01", *_COLON_IDS])


@pytest.mark.asyncio
async def test_a_scan_page_lists_colon_ids_and_skips_every_non_hash_family():
    cursor, facts = await get_facts_page(_Store(_mixed_rows()), 0, 100)
    assert cursor == 0 and sorted(f["fact_id"] for f in facts) == sorted(["plain01", *_COLON_IDS])


def _old_fact(metadata: dict) -> dict:
    return {b"content": b"c", b"metadata": json.dumps(metadata).encode(), b"timestamp": b"2020-01-01T00:00:00+00:00"}


def test_retention_keeps_memory_and_connector_facts_past_the_ttl_and_expires_an_ordinary_one():
    """Owner decision 2026-11-27: Claude-memory and connector-synced facts are exempt from age-based retention."""
    from datetime import datetime, timezone
    from unittest.mock import MagicMock

    from knowledge.claude_memory_importer import CATEGORY
    from knowledge.connectors.base import CONNECTOR_SOURCE_TYPE
    from tasks.knowledge_retention import _collect_expired_facts

    rows = {
        "fact:claude_code_memory:u1:slug": _old_fact({"category": CATEGORY}),
        "fact:gdrive:c1:file:x": _old_fact({"source_type": CONNECTOR_SOURCE_TYPE}),
        "fact:ext:feed:abc123": _old_fact({"source_type": CONNECTOR_SOURCE_TYPE, "stream_name": "feed"}),
        "fact:ordinary01": _old_fact({"category": "notes"}),
        "fact:collections:ordinary01": {},
    }
    client = MagicMock()
    client.scan.return_value = (0, list(rows))
    client.hget.side_effect = lambda key, field: rows[key][field.encode()]
    candidates, skipped = _collect_expired_facts(client, datetime(2025, 1, 1, tzinfo=timezone.utc))

    assert [fact_id for fact_id, _ in candidates] == ["ordinary01"] and skipped == 0
    assert is_retention_exempt(rows["fact:ext:feed:abc123"][b"metadata"]) and not is_retention_exempt(None)


def test_an_unloadable_exemption_rule_aborts_retention_instead_of_deleting_memory_facts(monkeypatch):
    """Fail-safe: an import failure must not turn "memory" into "not memory" (it would expire memory facts)."""
    from datetime import datetime, timezone
    from unittest.mock import MagicMock

    import tasks.knowledge_retention as retention

    def broken():
        raise ImportError("claude_memory_importer unavailable")

    monkeypatch.setattr(retention, "retention_exemption_rules", broken)
    monkeypatch.setattr("knowledge.fact_stream.retention_exemption_rules", broken)
    with pytest.raises(ImportError):
        retention._collect_expired_facts(MagicMock(), datetime(2025, 1, 1, tzinfo=timezone.utc))
    with pytest.raises(ImportError):
        is_retention_exempt(b"{}")


@pytest.mark.asyncio
async def test_retention_abort_reports_one_error_and_never_opens_the_knowledge_base():
    """An unloadable exemption rule aborts the run with errors=1 before any delete path is reached (#17530)."""
    import tasks.knowledge_retention as retention

    get_kb = AsyncMock()
    with (
        patch.object(retention, "_collect_expired_facts", side_effect=ImportError("rules unavailable")),
        patch("autobot_shared.redis_client.get_redis_client", return_value=MagicMock()),
        patch("knowledge.get_knowledge_base", get_kb),
    ):
        result = await retention._async_cleanup_expired_kb_entries(30)
    assert result == {"deleted_entries": 0, "skipped": 0, "errors": 1}
    get_kb.assert_not_called()


def test_the_exemption_load_failure_is_logged_again_after_a_successful_load(monkeypatch, caplog):
    import builtins
    import logging

    import knowledge.fact_stream as fs
    from autobot_shared.logging_once import reset_log_once

    real_import = builtins.__import__

    def failing(name, *a, **k):
        if name == "knowledge.claude_memory_importer":
            raise ImportError("down")
        return real_import(name, *a, **k)

    def failure_records():
        return [r for r in caplog.records if "Retention exemption rules cannot be loaded" in r.getMessage()]

    reset_log_once(fs.logger, fs._EXEMPTION_LOG_KEY)
    caplog.set_level(logging.WARNING, logger=fs.logger.name)
    monkeypatch.setattr(builtins, "__import__", failing)
    for _ in range(2):
        with pytest.raises(ImportError):
            fs.retention_exemption_rules()
    assert len(failure_records()) == 1  # logged once per outage
    monkeypatch.setattr(builtins, "__import__", real_import)
    fs.retention_exemption_rules()  # a successful load resets the log-once key
    monkeypatch.setattr(builtins, "__import__", failing)
    with pytest.raises(ImportError):
        fs.retention_exemption_rules()
    assert len(failure_records()) == 2  # the later outage is logged again
    reset_log_once(fs.logger, fs._EXEMPTION_LOG_KEY)


def _run_retention_task(result):
    import tasks.knowledge_retention as retention

    def close_coroutine_return_result(coro):
        coro.close()  # the real coroutine is built but never awaited under this fake
        return result

    with patch.object(retention, "run_in_worker_loop", side_effect=close_coroutine_return_result):
        return retention.cleanup_expired_kb_entries.run(30)


def test_a_retention_run_with_errors_surfaces_as_a_failed_task():
    """#22352: errors > 0 raises so the Celery task ends FAILURE, with the counts kept on the exception."""
    import tasks.knowledge_retention as retention

    partial = {"deleted_entries": 3, "skipped": 1, "errors": 2}
    with pytest.raises(retention.KBRetentionRunFailed) as caught:
        _run_retention_task(partial)
    assert caught.value.result == partial and "errors" in str(caught.value)


def test_the_task_wrapper_fails_on_the_exemption_load_abort_result():
    """The wrapper raises on the abort's ``errors: 1`` result; that the abort returns it is pinned by
    ``test_retention_abort_reports_one_error_and_never_opens_the_knowledge_base``."""
    import tasks.knowledge_retention as retention

    with pytest.raises(retention.KBRetentionRunFailed) as caught:
        _run_retention_task({"deleted_entries": 0, "skipped": 0, "errors": 1})
    assert caught.value.result["errors"] == 1


def test_kb_retention_run_failed_survives_pickle_round_trip():
    """#22352: Celery rebuilds the exception via ``cls(*args)``; ``.result`` must stay the counts dict."""
    import pickle

    import tasks.knowledge_retention as retention

    result = {"deleted_entries": 3, "skipped": 1, "errors": 2}
    rebuilt = pickle.loads(pickle.dumps(retention.KBRetentionRunFailed(result)))
    assert rebuilt.result == result and "'errors': 2" in str(rebuilt)


def test_a_clean_retention_run_returns_its_result_unchanged():
    clean = {"deleted_entries": 4, "skipped": 1, "errors": 0}
    assert _run_retention_task(clean) == clean
