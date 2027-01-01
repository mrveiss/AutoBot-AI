# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No answer is invented and no failure is simulated on the Claude request path (#24527).

The second part is #24547: work that is not done is refused, and a state nobody read is ``unknown``. The NPU pipeline,
the migrate route, the GPU route and agent health are covered next to their own modules.
"""

import asyncio
import hashlib
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from api import llm_optimization
from utils import long_running_operations_framework as framework
from utils.background_llm_sync import BackgroundLLMSync
from utils.claude_api_integration import AutoBotClaudeAPIAdapter, ClaudeAPIBatchManager, ClaudeAPIConfig
from utils.degradation_cache import CachedResponseStrategy, DegradationLevel, NoSenderError, RateLimitedError
from utils.gpu_optimization import benchmarking
from utils.graceful_degradation import GracefulDegradationManager
from utils.todowrite_optimizer import TodoWriteOptimizer

QUESTION = "How do generators work in Python?"


def _manager(cache_dir, send=None, allowed=True) -> ClaudeAPIBatchManager:
    config = ClaudeAPIConfig(
        enable_batching=False, enable_pattern_analysis=False, enable_todowrite_optimization=False, send=send
    )
    with patch("utils.degradation_cache.response_cache_dir", return_value=cache_dir):
        manager = ClaudeAPIBatchManager(config)
    manager.rate_limiter = MagicMock()
    manager.rate_limiter.can_make_request.return_value = {"can_proceed": allowed}
    return manager


def _write_old_entry(cache_dir, request: str):
    """A cache entry as the code before #24527 wrote it: no format mark, invented text."""
    name = hashlib.md5(request.encode(), usedforsecurity=False).hexdigest()
    entry = cache_dir / f"{name}.json"
    content = f"Normal response to: {request[:50]}..."
    entry.write_text(json.dumps({"request": request, "content": content, "timestamp": time.time()}), encoding="utf-8")
    return entry


@pytest.mark.asyncio
async def test_submit_request_returns_the_senders_answer_and_stores_nothing(tmp_path):
    send = AsyncMock(return_value="real answer")

    answer = await _manager(tmp_path, send=send).submit_request(QUESTION)

    assert answer == "real answer"
    send.assert_awaited_once_with(QUESTION)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_submit_request_without_a_sender_refuses_and_caches_nothing(tmp_path):
    manager = _manager(tmp_path)

    with pytest.raises(NoSenderError):
        await manager.submit_request(QUESTION)

    assert list(tmp_path.iterdir()) == []
    assert (await manager.get_metrics())["individual_requests"] == 0


@pytest.mark.asyncio
async def test_handle_request_without_a_sender_refuses_and_counts_nothing(tmp_path):
    degradation = GracefulDegradationManager(tmp_path)

    with pytest.raises(NoSenderError):
        await degradation.handle_request(QUESTION)

    metrics = await degradation.get_metrics()
    assert (metrics["total_requests"], metrics["successful_requests"]) == (0, 0)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_a_working_sender_never_meets_a_simulated_failure(tmp_path):
    degradation = GracefulDegradationManager(tmp_path)
    send = AsyncMock(return_value="real answer")

    sources = {(await degradation.handle_request(f"question {n}", send=send)).source for n in range(60)}

    assert sources == {"primary_service"}
    assert (await degradation.get_metrics())["successful_requests"] == 60
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_a_failing_sender_counts_as_a_failure(tmp_path):
    degradation = GracefulDegradationManager(tmp_path)

    answer = await degradation.handle_request(QUESTION, send=AsyncMock(side_effect=RuntimeError("down")))

    assert answer.source != "primary_service"
    state = await degradation.get_service_status()
    assert (state.consecutive_failures, state.last_success) == (1, None)


@pytest.mark.asyncio
async def test_at_the_limit_the_request_is_refused_unsent(tmp_path):
    send = AsyncMock()
    manager = _manager(tmp_path, send=send, allowed=False)

    with pytest.raises(RateLimitedError):
        await manager.submit_request(QUESTION)

    send.assert_not_awaited()
    assert (await manager.get_metrics())["conversation_crashes_prevented"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", [QUESTION, QUESTION + " please"], ids=["same_request", "similar_request"])
async def test_an_old_invented_entry_is_never_served_and_stays_on_disk(tmp_path, asked):
    entry = _write_old_entry(tmp_path, QUESTION)
    degradation = GracefulDegradationManager(tmp_path)
    await degradation.force_degradation_level(DegradationLevel.MINIMAL)

    answer = await degradation.handle_request(asked, send=AsyncMock())

    assert not await CachedResponseStrategy(tmp_path).can_handle(asked, {})
    assert (answer.cached, answer.source) == (False, "template_response")
    assert "Normal response to" in await asyncio.to_thread(entry.read_text, encoding="utf-8")


@pytest.mark.asyncio
async def test_at_the_limit_the_provider_sends_the_original_and_nothing_is_invented(tmp_path):
    from llm_shared.models import LLMRequest
    from llm_shared.providers.anthropic import AnthropicProvider

    manager = _manager(tmp_path, allowed=False)
    await manager.start()
    adapter = AutoBotClaudeAPIAdapter()
    adapter.manager, adapter._initialized = manager, True
    block = MagicMock(type="text", text="from the model")
    usage = MagicMock(input_tokens=1, output_tokens=1, output_tokens_details=None)
    client = MagicMock()
    client.messages.create = AsyncMock(
        return_value=MagicMock(content=[block], model="m", stop_reason="end_turn", usage=usage)
    )
    provider = AnthropicProvider(settings={"api_key": "test-key"})
    request = LLMRequest(messages=[{"role": "user", "content": QUESTION}], model_name="m")

    with (
        patch("llm_shared.providers.anthropic._get_adapter_sync", return_value=adapter),
        patch.object(provider, "_ensure_client", return_value=client),
    ):
        response = await provider._chat_completion_impl(request)

    assert response.content == "from the model"
    assert client.messages.create.call_args.kwargs["messages"] == [{"role": "user", "content": QUESTION}]
    assert (await manager.get_metrics())["rate_limit_hits"] == 1
    assert (await manager.degradation_manager.get_metrics())["successful_requests"] == 0
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_a_todowrite_batch_that_is_not_sent_is_not_a_success():
    optimizer = TodoWriteOptimizer()
    todo = optimizer._create_optimized_todo_item("write the docs", "pending", "Writing the docs", 5, None)
    optimizer.pending_todos.append(todo)

    assert await optimizer.force_optimization() is None

    stats = optimizer.get_optimization_stats()
    assert stats["optimization_stats"]["api_calls_saved"] == 0
    assert stats["optimization_stats"]["total_optimizations"] == 0
    assert stats["pending_todos_count"] == 1


@pytest.mark.asyncio
async def test_a_queued_todo_is_reported_as_queued():
    optimizer = TodoWriteOptimizer()

    assert optimizer.add_todo_for_optimization("write the release notes") is True
    assert optimizer.add_todo_for_optimization("rotate certificates") is True


@pytest.mark.asyncio
async def test_a_full_pending_list_refuses_the_next_todo_and_tells_the_caller(tmp_path):
    manager = _manager(tmp_path)
    manager.todowrite_optimizer = TodoWriteOptimizer({"max_batch_size": 2})
    todos = [{"content": text} for text in ("write the release notes", "fix login bug", "rotate certificates")]

    result = await manager.submit_todowrite(todos)

    assert result == {"status": "queued", "todos_queued": 2, "todos_not_queued": 1}
    assert [todo.content for todo in manager.todowrite_optimizer.pending_todos] == [t["content"] for t in todos[:2]]


@pytest.mark.asyncio
async def test_todos_that_cannot_be_queued_are_sent_as_text_and_the_answer_is_returned(tmp_path):
    manager = _manager(tmp_path, send=AsyncMock(return_value="real answer"))
    manager.todowrite_optimizer = TodoWriteOptimizer({"max_batch_size": 0})

    result = await manager.submit_todowrite([{"content": "write the release notes"}])

    assert result == {"status": "sent_as_text", "todos_queued": 0, "todos_not_queued": 1, "answer": "real answer"}


@pytest.mark.asyncio
async def test_a_batchable_request_is_sent_without_waiting_for_a_batch(tmp_path):
    send = AsyncMock(return_value="real answer")
    config = ClaudeAPIConfig(enable_pattern_analysis=False, enable_todowrite_optimization=False, send=send)
    with patch("utils.degradation_cache.response_cache_dir", return_value=tmp_path):
        manager = ClaudeAPIBatchManager(config)
    manager.rate_limiter = None

    # far below the request timeout the batch path used to wait out
    answer = await asyncio.wait_for(manager.submit_request(QUESTION, context_type="code_analysis"), 5)

    assert (answer, manager.batcher) == ("real answer", None)


# --- #24547: work that is not done ---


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
