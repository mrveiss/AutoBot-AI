# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The quality score and the warnings count of the Knowledge health strip (#22027)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import fakeredis
import fakeredis.aioredis
import pytest

from api.knowledge_maintenance import _determine_health_status
from autobot_shared.ssot_config import config
from knowledge import quality_figures as figures_module
from knowledge.facts import FactsMixin
from knowledge.quality_figures import quality_figures, reader_totals
from knowledge.source_liveness import PROBE_ABSENT, PROBE_RESOLVED, missing_source_ids
from knowledge.stats import StatsMixin
from models.knowledge_fact import KnowledgeFact
from tests.helpers._sqlite_test_engine import real_savepoint_session_factory

_NOW = datetime.now(tz=timezone.utc)
_FRESH = _NOW.isoformat()
_TWO_YEARS_AGO = (_NOW - timedelta(days=730)).isoformat()
_REJECTED = {"verification_status": "rejected"}
_QUARANTINED = {"collection": config.research_quarantine_collection}


class _KB(StatsMixin, FactsMixin):
    def __init__(self) -> None:
        server = fakeredis.FakeServer()
        self.writer = fakeredis.FakeRedis(server=server)
        self.reader = fakeredis.aioredis.FakeRedis(server=server)

    def ensure_initialized(self) -> None:
        pass

    def redis(self):
        return self.reader

    def put(self, fact_id, content=None, metadata=None, timestamp=_FRESH, **stamps) -> None:
        mapping = {"content": content or f"The relay {fact_id} restarts at three.", "timestamp": timestamp}
        mapping["metadata"] = json.dumps(metadata or {})
        self.writer.hset(f"fact:{fact_id}", mapping={**mapping, **stamps})


async def _figures(kb, missing=frozenset()):
    with patch.object(figures_module, "missing_source_ids", AsyncMock(return_value=set(missing))):
        return await quality_figures(kb)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fact, missing",
    [
        ({"metadata": _REJECTED}, set()),
        ({"metadata": {"superseded_pending": True}}, set()),
        ({"vectorization_status": "failed"}, set()),
        ({"timestamp": _TWO_YEARS_AGO}, set()),
        ({}, {"odd"}),
        ({"content": "The relay good restarts at three."}, set()),
    ],
    ids=["rejected", "superseded", "vectorization-failed", "stale", "source-missing", "duplicate"],
)
async def test_each_reason_counts_the_fact_and_a_sound_fact_is_not_counted(fact, missing) -> None:
    kb = _KB()
    kb.put("good", timestamp=(_NOW - timedelta(days=1)).isoformat())
    assert (await _figures(kb))["warnings_count"] == 0

    kb = _KB()
    kb.put("good", timestamp=(_NOW - timedelta(days=1)).isoformat())
    kb.put("odd", **fact)
    assert (await _figures(kb, missing))["warnings_count"] == 1


@pytest.mark.asyncio
async def test_a_fact_with_two_reasons_is_counted_once() -> None:
    kb = _KB()
    kb.put("both", metadata=_REJECTED, vectorization_status="failed", timestamp=_TWO_YEARS_AGO)

    assert (await _figures(kb, {"both"}))["warnings_count"] == 1


@pytest.mark.asyncio
async def test_a_quarantined_fact_is_counted_apart_and_not_as_a_warning() -> None:
    kb = _KB()
    kb.put("good")
    kb.put("held", metadata={**_QUARANTINED, **_REJECTED})

    figures = await _figures(kb)

    assert (figures["quarantined_count"], figures["warnings_count"]) == (1, 0)
    assert "quarantined_count" not in reader_totals(figures)


@pytest.mark.asyncio
async def test_the_score_is_the_one_the_quality_report_gives() -> None:
    kb = _KB()
    kb.put("tagged", metadata={"category": "net", "tags": ["relay"], "title": "Relay"})
    kb.put("bare", content="short")
    kb.put("held", metadata=_QUARANTINED, content="x")

    figures = await _figures(kb)
    report = await kb.get_data_quality_metrics()

    assert figures["quality_score"] == report["overall_score"]
    assert 0 < figures["quality_score"] < 100


@pytest.mark.asyncio
async def test_an_empty_knowledge_base_has_no_score() -> None:
    figures = await _figures(_KB())

    assert (figures["quality_status"], figures["quality_score"], figures["warnings_count"]) == ("ok", None, 0)


_NO_FIGURES = {"quality_status": "unavailable", "quality_score": None, "warnings_count": None}


@pytest.mark.asyncio
async def test_without_the_database_no_fact_is_scanned_and_no_number_given() -> None:
    kb = _KB()
    kb.put("good")
    gone = AsyncMock(side_effect=OSError("database gone"))
    with patch.object(figures_module, "missing_source_ids", gone), patch.object(kb, "redis", wraps=kb.redis) as scan:
        assert await quality_figures(kb) == _NO_FIGURES
        assert await quality_figures(kb) == _NO_FIGURES

    assert (scan.call_count, gone.await_count) == (0, 1)


@pytest.mark.asyncio
async def test_a_failed_scan_is_not_repeated_at_once_and_is_tried_again_later() -> None:
    kb = _KB()
    kb.put("good")
    with patch.object(kb, "redis", side_effect=ConnectionError("store gone")) as scan:
        assert await _figures(kb) == _NO_FIGURES
        assert await _figures(kb) == _NO_FIGURES
    assert scan.call_count == 1

    kb = _KB()
    kb.put("good")
    with patch.object(figures_module, "QUALITY_FIGURES_RETRY_SECONDS", 0):
        with patch.object(kb, "redis", side_effect=ConnectionError("store gone")):
            assert await _figures(kb) == _NO_FIGURES
        assert (await _figures(kb))["quality_status"] == "ok"


@pytest.mark.asyncio
async def test_a_second_request_does_not_read_the_facts_again() -> None:
    kb = _KB()
    kb.put("good")
    first = await _figures(kb)
    kb.put("later", metadata=_REJECTED)

    assert await _figures(kb) == first


@pytest.mark.asyncio
async def test_a_failed_read_is_degraded_in_the_report_and_the_dashboard() -> None:
    kb = _KB()
    with patch.object(kb, "redis", side_effect=ConnectionError("host and port of the store")):
        report = await kb.get_data_quality_metrics()

    assert report["status"] == "error" and "overall_score" not in report
    assert "port" not in report["message"]
    assert _determine_health_status({"status": "online"}, report) == "degraded"


@pytest.mark.asyncio
async def test_a_source_counts_as_missing_when_it_was_seen_gone_or_not_there() -> None:
    async for factory in real_savepoint_session_factory([KnowledgeFact.__table__]):
        async with factory() as session:
            session.add(KnowledgeFact(id="gone", content="a", content_hash="a", source_gone_at=_NOW))
            session.add(KnowledgeFact(id="absent", content="b", content_hash="b", source_last_probe=PROBE_ABSENT))
            session.add(KnowledgeFact(id="there", content="c", content_hash="c", source_last_probe=PROBE_RESOLVED))
            session.add(KnowledgeFact(id="never-looked", content="d", content_hash="d"))
            await session.commit()

        with patch("knowledge.source_liveness.get_async_session_factory", return_value=factory):
            assert await missing_source_ids() == {"gone", "absent"}


@pytest.mark.asyncio
async def test_only_what_the_figures_need_is_kept_of_a_fact() -> None:
    kb = _KB()
    kb.put("one", content="x" * 500, metadata={"category": "ops", "notes": "y" * 500})
    kb.put("two", content="x" * 500, metadata={"notes": "only"})

    kept = {fact["fact_id"]: fact for fact in await figures_module._read_facts(kb)}

    assert kept["one"]["metadata"] == {"category": "ops"}
    assert kept["two"]["metadata"], "a fact with metadata still has some"
    text = kept["one"]["content"]
    assert not isinstance(text, str) and len(text) == 500 and text == kept["two"]["content"]
