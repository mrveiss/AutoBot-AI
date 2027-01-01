# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The synchronous Redis rule of the blocking-IO hook (#24525)."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from tools.lint.check_no_blocking_io_in_async import KNOWN_SYNC_REDIS, check_file, without_known

_REPO = Path(__file__).resolve().parents[2]


def _write(tmp_path: Path, source: str) -> Path:
    p = tmp_path / "sample.py"
    p.write_text(textwrap.dedent(source).lstrip(), encoding="utf-8")
    return p


def _redis_lines(tmp_path: Path, source: str) -> list[int]:
    return sorted(v.line for v in check_file(_write(tmp_path, source)) if v.kind == "sync Redis")


class TestSyncRedisInAsync:
    def test_a_client_made_in_the_function_or_at_module_level_is_flagged(self, tmp_path: Path) -> None:
        src = """
        shared = get_redis_client(database="main")

        async def route():
            client = get_redis_client(async_client=False, database="main")
            client.get("a")
            shared.set("a", 1)
            get_redis_client().ping()
        """
        assert _redis_lines(tmp_path, src) == [5, 6, 7]

    def test_an_attribute_bound_in_another_method_of_the_file_is_flagged(self, tmp_path: Path) -> None:
        src = """
        class Service:
            def __init__(self, injected=None):
                self.redis = injected or get_redis_client()

            async def read(self):
                return self.redis.get("a")
        """
        assert _redis_lines(tmp_path, src) == [6]

    def test_a_pipeline_and_a_pubsub_are_flagged_where_they_send(self, tmp_path: Path) -> None:
        src = """
        async def listen():
            client = get_redis_client()
            pipe = client.pipeline()
            pipe.get("a")
            pipe.execute()
            channel = client.pubsub()
            for message in channel.listen():
                pass
        """
        assert _redis_lines(tmp_path, src) == [5, 7]

    def test_async_clients_threads_and_sync_functions_are_not_flagged(self, tmp_path: Path) -> None:
        src = """
        async def route():
            client = await get_redis_client(async_client=True)
            await client.get("a")
            other = await get_async_redis_client()
            other.pipeline()
            sync = get_redis_client()
            await asyncio.to_thread(sync.get, "a")
            await asyncio.to_thread(lambda: sync.get("a"))

            def work():
                return sync.get("a")

        def plain():
            get_redis_client().get("a")
        """
        assert _redis_lines(tmp_path, src) == []

    def test_a_lambda_that_stays_on_the_loop_is_flagged(self, tmp_path: Path) -> None:
        src = """
        client = get_redis_client()

        async def route(ids):
            sorted(ids, key=lambda i: client.get(i))
            run_later(lambda: client.get("a"))
            queue.submit(lambda: client.get("a"))
            sorted(ids, key=lambda p: p.read_text())
        """
        assert _redis_lines(tmp_path, src) == [4, 5, 6]
        assert [v.line for v in check_file(tmp_path / "sample.py") if v.kind != "sync Redis"] == [7]

    def test_a_lambda_handed_to_a_thread_is_not_flagged(self, tmp_path: Path) -> None:
        src = """
        client = get_redis_client()

        async def route(loop, executor, p):
            await asyncio.to_thread(lambda: client.get("a"))
            await loop.run_in_executor(None, lambda: client.get("a"))
            executor.submit(lambda: client.get("a"))
            self._pool.submit(lambda: p.read_text())
        """
        assert check_file(_write(tmp_path, src)) == []

    @pytest.mark.parametrize("recorded", sorted(KNOWN_SYNC_REDIS))
    def test_the_recorded_calls_are_exactly_the_ones_left(self, recorded: str) -> None:
        found = check_file(_REPO / recorded)
        assert sum(v.kind == "sync Redis" for v in found) == KNOWN_SYNC_REDIS[recorded]
        assert [v for v in without_known(found, recorded) if v.kind == "sync Redis"] == []

    def test_one_call_more_than_recorded_reports_them_all(self, tmp_path: Path) -> None:
        src = """
        async def route():
            get_redis_client().get("a")
            get_redis_client().get("b")
        """
        found = check_file(_write(tmp_path, src))
        assert len(without_known(found, "autobot-backend/api/knowledge_connectors.py")) == 2

    @pytest.mark.parametrize(
        "converted",
        [
            "autobot-backend/api/analytics_bug_prediction_cache.py",
            "autobot-backend/api/batch_jobs.py",
            "autobot-backend/api/codebase_analytics/endpoints/call_graph.py",
            "autobot-backend/api/llm_providers.py",
            "autobot-backend/api/mobile_devices.py",
            "autobot-backend/api/service_monitor.py",
            "autobot-backend/services/nl_database_service.py",
            "autobot-backend/services/trigger_service.py",
            "autobot-backend/utils/hardware_metrics.py",
            "autobot-backend/utils/monitoring_alerts.py",
            "autobot-backend/utils/task_queue.py",
            "autobot-slm-backend/monitoring/business_intelligence_dashboard.py",
            "autobot-slm-backend/monitoring/performance_benchmark.py",
            "autobot-slm-backend/monitoring/performance_monitor.py",
        ],
    )
    def test_a_converted_file_sends_no_command_on_the_loop(self, converted: str) -> None:
        assert [v.line for v in check_file(_REPO / converted) if v.kind == "sync Redis"] == []
