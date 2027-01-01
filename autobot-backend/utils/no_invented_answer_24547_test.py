# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24547: work that is not done is refused, and a state nobody read is ``unknown``.

The NPU pipeline, the migrate route, the GPU route and agent health are covered
next to their own modules.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from api import llm_optimization
from utils import long_running_operations_framework as framework
from utils.background_llm_sync import BackgroundLLMSync
from utils.gpu_optimization import benchmarking


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name",
    [
        "benchmark_memory_bandwidth",
        "benchmark_compute_performance",
        "benchmark_mixed_precision",
        "benchmark_tensor_cores",
    ],
)
async def test_a_gpu_benchmark_gives_no_figure(name):
    with pytest.raises(NotImplementedError):
        await getattr(benchmarking, name)()


@pytest.mark.asyncio
async def test_the_gpu_suite_refuses_instead_of_reporting_a_failed_run():
    with pytest.raises(NotImplementedError):
        await benchmarking.run_comprehensive_benchmark(MagicMock())


@pytest.mark.asyncio
async def test_a_model_benchmark_is_not_reported_as_scheduled():
    model = MagicMock()
    model.name = "sample-model"
    optimizer = MagicMock()
    optimizer.refresh_available_models = AsyncMock(return_value=[model])

    with patch.object(llm_optimization, "get_model_optimizer", return_value=optimizer):
        with pytest.raises(HTTPException) as refused:
            await llm_optimization.benchmark_model(
                model_name="sample-model", admin_check=True, test_queries=None, iterations=3
            )

    assert refused.value.status_code == 501


@pytest.mark.asyncio
async def test_a_service_nobody_asked_is_unknown_and_counts_no_success():
    sync = BackgroundLLMSync()
    service = sync.services["ollama"]

    assert await sync.check_service_health(service) is False
    assert (service.status, service.success_count, service.response_time) == ("unknown", 0, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(("exit_code", "status"), [(0, "PASS"), (1, "FAIL"), (-1, "FAIL")])
async def test_the_suite_reports_what_the_test_run_did(tmp_path, exit_code, status):
    context = MagicMock()
    context.update_progress = AsyncMock()
    test_file = tmp_path / "sample_test.py"
    run = AsyncMock(return_value={"exit_code": exit_code})

    with patch.object(framework, "run_test_file", run):
        result, passed = await framework._execute_single_test(test_file, 0, 1, 0, 0, context)

    run.assert_awaited_once_with(test_file)
    assert (result["status"], passed) == (status, status == "PASS")
