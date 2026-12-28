# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""
API timing suite: the client side of a request over a mocked transport, serialisation and validation.

Issue #58 - Performance Benchmarking Suite
Issue #21680 - a name pytest collects and a runner it can import
Author: mrveiss
"""

import asyncio
from unittest.mock import AsyncMock, Mock, patch

import pytest

from autobot_shared.http_egress_guard import assert_egress_policy
from autobot_shared.logging_manager import get_logger
from autobot_shared.perf_work_budget import assert_within_work_budget, recording_work_units
from autobot_shared.ssot_config import config
from constants.api_constants import PATH_API_HEALTH
from testkit.benchmark_base import BenchmarkRunner, assert_performance

pytestmark = pytest.mark.performance

logger = get_logger(__name__)

# The budgets are work units (`autobot_shared.perf_work_budget`), not milliseconds (#15055). No run has measured these
# sites yet, because nothing could start the suite before #21680: each figure is the former millisecond ceiling, one
# unit for one millisecond. Lower them to what the first runs report, with headroom. A benchmark that never had a
# ceiling only checks that the operation succeeds: a budget comes from a measurement, never from a guess.

# Build URLs from centralized configuration
BASE_URL = config.backend_url


@pytest.fixture(autouse=True)
def _record_work_units(record_property):
    """Every measurement goes to the junit XML, green runs included (#15055)."""
    with recording_work_units(record_property):
        yield


class TestAPIEndpointBenchmarks:
    """Benchmark tests for API endpoints"""

    @pytest.fixture
    def runner(self):
        """Create benchmark runner"""
        return BenchmarkRunner(warmup_iterations=2, default_iterations=10)

    @pytest.fixture
    def mock_httpx_client(self):
        """Mock HTTP client for benchmarking without actual network calls"""
        with patch("httpx.AsyncClient") as mock:
            client_instance = AsyncMock()
            mock.return_value.__aenter__.return_value = client_instance

            # Configure mock responses
            health_response = Mock()  # httpx: the request is awaited, `.json()` is not
            health_response.json.return_value = {"status": "healthy", "uptime": 1000}
            health_response.status_code = 200

            client_instance.get.return_value = health_response
            client_instance.post.return_value = health_response

            yield client_instance

    @pytest.mark.asyncio
    async def test_health_endpoint_benchmark(self, runner, mock_httpx_client):
        """Benchmark health check endpoint performance"""
        import httpx

        async def health_check():
            url = f"{BASE_URL}{PATH_API_HEALTH}"
            await assert_egress_policy(url)
            async with httpx.AsyncClient() as client:
                response = await client.get(url)
                return response.json()

        result = await runner.run_async_benchmark(
            name="api_health_endpoint",
            func=health_check,
            iterations=20,
            metadata={"endpoint": PATH_API_HEALTH, "method": "GET"},
        )

        logger.info("Health Endpoint Benchmark:")
        logger.info("  Avg: %sms", f"{result.avg_time_ms:.2f}")
        logger.info("  P95: %sms", f"{result.p95_time_ms:.2f}")
        logger.info("  Ops/sec: %s", f"{result.ops_per_second:.2f}")

        assert result.passed
        assert_performance(result, budget_units=100.0)
        assert_within_work_budget(result.p95_time_ms, 200.0, f"{result.name} p95")

    @pytest.mark.asyncio
    async def test_chat_endpoint_benchmark(self, runner, mock_httpx_client):
        """Benchmark chat message processing endpoint"""
        import httpx

        async def send_chat():
            url = f"{BASE_URL}/api/chat/message"
            await assert_egress_policy(url)
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    url,
                    json={"message": "Test message", "session_id": "bench_001"},
                )
                return response.json()

        result = await runner.run_async_benchmark(
            name="api_chat_endpoint",
            func=send_chat,
            iterations=15,
            metadata={"endpoint": "/api/chat/message", "method": "POST"},
        )

        logger.info("Chat Endpoint Benchmark:")
        logger.info("  Avg: %sms", f"{result.avg_time_ms:.2f}")
        logger.info("  P95: %sms", f"{result.p95_time_ms:.2f}")
        logger.info("  Ops/sec: %s", f"{result.ops_per_second:.2f}")

        assert result.passed

    @pytest.mark.asyncio
    async def test_mcp_tools_list_benchmark(self, runner, mock_httpx_client):
        """Benchmark MCP tools listing endpoint"""
        import httpx

        async def list_tools():
            url = f"{BASE_URL}/api/mcp/tools"
            await assert_egress_policy(url)
            async with httpx.AsyncClient() as client:
                response = await client.get(url)
                return response.json()

        result = await runner.run_async_benchmark(
            name="api_mcp_tools_list",
            func=list_tools,
            iterations=20,
            metadata={"endpoint": "/api/mcp/tools", "method": "GET"},
        )

        logger.info("MCP Tools List Benchmark:")
        logger.info("  Avg: %sms", f"{result.avg_time_ms:.2f}")
        logger.info("  P95: %sms", f"{result.p95_time_ms:.2f}")

        assert result.passed

    @pytest.mark.asyncio
    async def test_knowledge_search_benchmark(self, runner, mock_httpx_client):
        """Benchmark knowledge base search endpoint"""
        import httpx

        async def search_knowledge():
            url = f"{BASE_URL}/api/knowledge/query"
            await assert_egress_policy(url)
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    url,
                    json={"query": "test query", "top_k": 5},
                )
                return response.json()

        result = await runner.run_async_benchmark(
            name="api_knowledge_search",
            func=search_knowledge,
            iterations=10,
            metadata={"endpoint": "/api/knowledge/query", "method": "POST", "top_k": 5},
        )

        logger.info("Knowledge Search Benchmark:")
        logger.info("  Avg: %sms", f"{result.avg_time_ms:.2f}")
        logger.info("  P95: %sms", f"{result.p95_time_ms:.2f}")

        assert result.passed

    @pytest.mark.asyncio
    async def test_concurrent_requests_benchmark(self, runner, mock_httpx_client):
        """Benchmark concurrent request handling"""
        import httpx

        async def concurrent_health_checks():
            url = f"{BASE_URL}{PATH_API_HEALTH}"
            await assert_egress_policy(url)
            async with httpx.AsyncClient() as client:
                tasks = [client.get(url) for _ in range(5)]
                responses = await asyncio.gather(*tasks)
                return [r.json() for r in responses]

        result = await runner.run_async_benchmark(
            name="api_concurrent_requests",
            func=concurrent_health_checks,
            iterations=10,
            metadata={"concurrent_requests": 5, "endpoint": PATH_API_HEALTH},
        )

        logger.info("Concurrent Requests Benchmark (5 concurrent):")
        logger.info("  Avg: %sms", f"{result.avg_time_ms:.2f}")
        logger.info("  P95: %sms", f"{result.p95_time_ms:.2f}")

        assert result.passed

    def test_json_serialization_benchmark(self, runner):
        """Benchmark JSON serialization performance"""
        import json

        test_data = {
            "agents": [{"id": f"agent_{i}", "status": "active", "tasks": [1, 2, 3]} for i in range(100)],
            "metrics": {"cpu": 45.2, "memory": 67.8, "requests": 1000},
            "config": {"debug": False, "log_level": "INFO", "max_workers": 4},
        }

        def serialize():
            return json.dumps(test_data)

        result = runner.run_benchmark(
            name="json_serialization_100_agents",
            func=serialize,
            iterations=100,
            metadata={"data_size": "100 agents"},
        )

        logger.info("JSON Serialization Benchmark:")
        logger.info("  Avg: %sms", f"{result.avg_time_ms:.4f}")
        logger.info("  Ops/sec: %s", f"{result.ops_per_second:.2f}")

        assert result.passed
        assert_performance(result, budget_units=1.0)

    def test_json_deserialization_benchmark(self, runner):
        """Benchmark JSON deserialization performance"""
        import json

        test_json = json.dumps(
            {
                "agents": [{"id": f"agent_{i}", "status": "active", "tasks": [1, 2, 3]} for i in range(100)],
                "metrics": {"cpu": 45.2, "memory": 67.8, "requests": 1000},
            }
        )

        def deserialize():
            return json.loads(test_json)

        result = runner.run_benchmark(
            name="json_deserialization_100_agents",
            func=deserialize,
            iterations=100,
            metadata={"data_size": "100 agents"},
        )

        logger.info("JSON Deserialization Benchmark:")
        logger.info("  Avg: %sms", f"{result.avg_time_ms:.4f}")
        logger.info("  Ops/sec: %s", f"{result.ops_per_second:.2f}")

        assert result.passed
        assert_performance(result, budget_units=1.0)


class TestAPIResponseTimeBenchmarks:
    """Test API response time requirements"""

    @pytest.fixture
    def runner(self):
        return BenchmarkRunner()

    def test_pydantic_validation_benchmark(self, runner):
        """Benchmark Pydantic model validation"""
        from typing import List

        from pydantic import BaseModel

        class AgentModel(BaseModel):
            id: str
            name: str
            status: str
            tasks: List[int]
            metadata: dict | None = None

        test_data = {
            "id": "agent_001",
            "name": "Test Agent",
            "status": "active",
            "tasks": [1, 2, 3, 4, 5],
            "metadata": {"created": "2025-01-01"},
        }

        def validate():
            return AgentModel(**test_data)

        result = runner.run_benchmark(
            name="pydantic_model_validation",
            func=validate,
            iterations=100,
            metadata={"model": "AgentModel"},
        )

        logger.info("Pydantic Validation Benchmark:")
        logger.info("  Avg: %sms", f"{result.avg_time_ms:.4f}")
        logger.info("  Ops/sec: %s", f"{result.ops_per_second:.2f}")

        assert result.passed
        assert_performance(result, budget_units=0.5)

    def test_uuid_generation_benchmark(self, runner):
        """Benchmark UUID generation performance"""
        import uuid

        def generate_uuid():
            return str(uuid.uuid4())

        result = runner.run_benchmark(
            name="uuid_generation",
            func=generate_uuid,
            iterations=1000,
            metadata={"type": "uuid4"},
        )

        logger.info("UUID Generation Benchmark:")
        logger.info("  Avg: %sms", f"{result.avg_time_ms:.6f}")
        logger.info("  Ops/sec: %s", f"{result.ops_per_second:.2f}")

        assert result.passed
        assert_performance(result, budget_units=0.1)
