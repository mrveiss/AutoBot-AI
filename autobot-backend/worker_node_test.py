# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Test suite for refactored WorkerNode with Strategy Pattern

Verifies that the refactored execute_task method maintains
all original functionality while reducing nesting depth.
"""

import ast
import asyncio
import importlib
import inspect
import json
import sys
import textwrap
import threading
import types
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared import redis_subscription
from autobot_shared.async_compat import pending_background_tasks
from autobot_shared.eventually import eventually
from autobot_shared.testkit.fake_pubsub import QueueSyncPubSub
from llm_shared.models import LLMResponse
from task_handlers import TaskExecutor
from tests.helpers._llm_service_double import make_llm_service_double
from worker_node import WorkerNode


class TestWorkerNodeRefactored:
    """Test refactored WorkerNode functionality"""

    @pytest.fixture
    def worker_node(self):
        """Create a WorkerNode instance for testing"""
        with patch("worker_node.get_redis_client", return_value=None):
            worker = WorkerNode()
            # Mock the modules to avoid dependencies
            worker.llm_service = make_llm_service_double()  # #19649
            worker.knowledge_base = MagicMock()
            worker.gui_controller = MagicMock()
            worker.system_integration = MagicMock()
            worker.security_layer = MagicMock()
            worker.security_layer.check_permission = MagicMock(return_value=True)
            worker.security_layer.audit_log = MagicMock()
            return worker

    def test_task_executor_initialized(self, worker_node):
        """Test that TaskExecutor is properly initialized"""
        assert hasattr(worker_node, "task_executor")
        assert isinstance(worker_node.task_executor, TaskExecutor)

    def test_task_executor_has_handlers(self, worker_node):
        """Test that TaskExecutor has all expected handlers registered"""
        expected_task_types = [
            "llm_chat_completion",
            "kb_add_file",
            "kb_search",
            "kb_store_fact",
            "execute_shell_command",
            "gui_click_element",
            "gui_read_text_from_region",
            "gui_type_text",
            "gui_move_mouse",
            "gui_bring_window_to_front",
            "system_query_info",
            "system_list_services",
            "system_manage_service",
            "system_execute_command",
            "system_get_process_info",
            "system_terminate_process",
            "web_fetch",
            "respond_conversationally",
            "ask_user_for_manual",
            "ask_user_command_approval",
        ]

        registered_types = worker_node.task_executor.get_supported_task_types()

        for task_type in expected_task_types:
            assert task_type in registered_types, f"Task type '{task_type}' not registered"

    @pytest.mark.asyncio
    async def test_permission_denied(self, worker_node):
        """Test that permission denied is handled correctly"""
        worker_node.security_layer.check_permission = MagicMock(return_value=False)

        task_payload = {
            "type": "llm_chat_completion",
            "task_id": "test_123",
            "user_role": "guest",
            "model_name": "test_model",
            "messages": [],
        }

        result = await worker_node.execute_task(task_payload)

        assert result["status"] == "error"
        assert "Permission denied" in result["message"]
        worker_node.security_layer.audit_log.assert_called()

    @pytest.mark.asyncio
    async def test_unknown_task_type(self, worker_node):
        """Test that unknown task types are handled gracefully"""
        task_payload = {
            "type": "unknown_task_type",
            "task_id": "test_123",
            "user_role": "admin",
        }

        result = await worker_node.execute_task(task_payload)

        assert result["status"] == "error"
        assert "Unsupported task type" in result["message"]

    @pytest.mark.asyncio
    async def test_llm_chat_completion_success(self, worker_node):
        """Test successful LLM chat completion task"""
        worker_node.llm_service.chat.return_value = LLMResponse(content="Test response", model="test_model")

        task_payload = {
            "type": "llm_chat_completion",
            "task_id": "test_123",
            "user_role": "admin",
            "model_name": "test_model",
            "messages": [{"role": "user", "content": "test"}],
        }

        result = await worker_node.execute_task(task_payload)

        # #7154: worker_node now wraps every response in a {status, message,
        # data} envelope. The actual response sits at result["data"]["response"].
        assert result["status"] == "success"
        assert "data" in result
        assert "response" in result["data"]
        worker_node.llm_service.chat.assert_called_once()
        worker_node.security_layer.audit_log.assert_called()

    @pytest.mark.asyncio
    async def test_kb_search_success(self, worker_node):
        """Test successful knowledge base search task"""
        worker_node.knowledge_base.search = AsyncMock(return_value=[{"content": "test result"}])

        task_payload = {
            "type": "kb_search",
            "task_id": "test_123",
            "user_role": "admin",
            "query": "test query",
            "n_results": 5,
        }

        result = await worker_node.execute_task(task_payload)

        # #7154: worker_node envelope — actual results at result["data"]["results"].
        assert result["status"] == "success"
        assert "data" in result
        assert "results" in result["data"]
        worker_node.knowledge_base.search.assert_called_once_with("test query", 5)

    @pytest.mark.asyncio
    async def test_system_query_info(self, worker_node):
        """Test system query info task"""
        worker_node.system_integration.query_system_info = MagicMock(return_value={"status": "success", "info": {}})

        task_payload = {
            "type": "system_query_info",
            "task_id": "test_123",
            "user_role": "admin",
        }

        result = await worker_node.execute_task(task_payload)

        assert result["status"] == "success"
        worker_node.system_integration.query_system_info.assert_called_once()

    @pytest.mark.asyncio
    async def test_missing_required_parameter(self, worker_node):
        """Test that missing required parameters are handled"""
        task_payload = {
            "type": "llm_chat_completion",
            "task_id": "test_123",
            "user_role": "admin",
            # Missing required 'model_name' and 'messages'
        }

        result = await worker_node.execute_task(task_payload)

        assert result["status"] == "error"
        assert "parameter" in result["message"].lower()

    # #13311 triage: these two stay source-level. They are *complexity metrics*,
    # not behavioural contracts asserted by grep — "how deeply nested is this
    # function" has no runtime observable, so measuring the code is the only
    # way to measure it. What changed is that they now measure the syntax tree
    # rather than leading whitespace: a wrapped argument list or a black
    # reformat used to move the number without changing the nesting at all.

    MAX_BLOCK_DEPTH = 6
    MAX_STATEMENTS = 100

    @staticmethod
    def _execute_task_ast() -> ast.AST:
        return ast.parse(textwrap.dedent(inspect.getsource(WorkerNode.execute_task))).body[0]

    @classmethod
    def _block_depth(cls, node, depth: int = 0) -> int:
        """Deepest nesting of control-flow blocks, ignoring line wrapping."""
        nesting = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try)
        deepest = depth
        for child in ast.iter_child_nodes(node):
            child_depth = depth + 1 if isinstance(child, nesting) else depth
            deepest = max(deepest, cls._block_depth(child, child_depth))
        return deepest

    def test_reduced_nesting_depth(self):
        """The refactoring goal: nesting well below the original 21 levels."""
        depth = self._block_depth(self._execute_task_ast())

        assert depth <= self.MAX_BLOCK_DEPTH, f"execute_task nests {depth} blocks deep (limit {self.MAX_BLOCK_DEPTH})"

    def test_the_depth_metric_counts_nesting_not_indentation(self):
        """Guard the guard: a metric that always returns 0 passes everything."""
        deep = ast.parse("def f():\n if a:\n  for b in c:\n   while d:\n    pass\n").body[0]
        wrapped = ast.parse("def f():\n return g(\n  1,\n  2,\n )\n").body[0]

        assert self._block_depth(deep) == 3
        assert self._block_depth(wrapped) == 0, "line wrapping must not read as nesting"

    def test_line_count_reduction(self):
        """Original was 424 lines; the refactor targeted roughly 60."""
        statements = sum(1 for node in ast.walk(self._execute_task_ast()) if isinstance(node, ast.stmt))

        assert statements < self.MAX_STATEMENTS, f"execute_task still has {statements} statements"


class TestGUIControllerPlatformGate:
    """Issue #11970: the GUIController platform gate must select the real
    (pyautogui/Xvfb) controller on Linux and the no-op dummy elsewhere --
    NOT the previously-inverted opposite.
    """

    @pytest.fixture(autouse=True)
    def _restore_real_worker_node_module(self):
        """Reload the real worker_node module after each test in this class.

        Tests here mutate sys.modules['worker_node'] via reload-under-mock;
        leaving a mocked-platform copy cached in sys.modules could leak into
        any other code in the same session that does `import worker_node`.
        """
        yield
        sys.modules.pop("worker_node", None)
        import worker_node  # noqa: F401 - re-import restores the real module state

    def _reload_worker_node(self, monkeypatch, platform: str, fake_gui_controller=None):
        """Reload worker_node with a mocked platform + gui_controller import."""
        monkeypatch.setattr(sys, "platform", platform)
        if fake_gui_controller is not None:
            monkeypatch.setitem(sys.modules, "gui_controller", fake_gui_controller)
        else:
            # Force `from gui_controller import GUIController` to raise ImportError.
            monkeypatch.setitem(sys.modules, "gui_controller", None)
        sys.modules.pop("worker_node", None)
        import worker_node as reloaded

        return reloaded

    def _make_fake_gui_controller_module(self):
        """Build a minimal fake gui_controller module exposing GUIController."""
        mod = types.ModuleType("gui_controller")

        class FakeGUIController:
            pass

        mod.GUIController = FakeGUIController
        return mod

    def test_linux_with_display_uses_real_controller(self, monkeypatch):
        """Linux + a reachable display must select gui_controller (real)."""
        fake_module = self._make_fake_gui_controller_module()

        reloaded = self._reload_worker_node(monkeypatch, "linux", fake_gui_controller=fake_module)

        assert reloaded.GUIController is fake_module.GUIController
        assert reloaded.GUI_AUTOMATION_SUPPORTED is True

    def test_linux_headless_falls_back_to_dummy(self, monkeypatch):
        """Linux with no display available (import failure) must fall back
        to gui_controller_dummy rather than crashing worker startup.
        """
        import gui_controller_dummy

        reloaded = self._reload_worker_node(monkeypatch, "linux", fake_gui_controller=None)

        assert reloaded.GUIController is gui_controller_dummy.DummyGUIController
        assert reloaded.GUI_AUTOMATION_SUPPORTED is False

    def test_non_linux_uses_dummy_controller(self, monkeypatch):
        """Non-Linux platforms must always use the no-op dummy controller."""
        import gui_controller_dummy

        fake_module = self._make_fake_gui_controller_module()
        reloaded = self._reload_worker_node(monkeypatch, "win32", fake_gui_controller=fake_module)

        assert reloaded.GUIController is gui_controller_dummy.DummyGUIController
        assert reloaded.GUI_AUTOMATION_SUPPORTED is False


class TestNvidiaSmiDetails:
    """#16289: WorkerNode reads GPU details through autobot_shared.gpu_telemetry."""

    GPU_A = {
        "name": "NVIDIA Test GPU A",
        "memory.total": "16384",
        "memory.used": "4096",
        "memory.free": "12288",
        "utilization.gpu": "30",
        "utilization.memory": "25",
    }

    @staticmethod
    def _details(rows):
        # TestGuiAutomation above pops sys.modules["worker_node"] and re-imports
        # it, so the module-level WorkerNode can belong to a module object that
        # patch("worker_node...") no longer reaches. Resolve both from the live one.
        live = importlib.import_module("worker_node")
        with patch.object(live, "query_nvidia_gpus", return_value=rows) as query:
            details = live.WorkerNode._get_nvidia_smi_details(live.WorkerNode.__new__(live.WorkerNode))
        query.assert_called_once_with(live._NVIDIA_DETAIL_FIELDS)
        return details

    def test_each_gpu_row_becomes_its_own_entry(self):
        gpu_b = {**self.GPU_A, "name": "NVIDIA Test GPU B", "memory.total": "6144"}

        details = self._details([self.GPU_A, gpu_b])

        assert [entry["name"] for entry in details] == ["NVIDIA Test GPU A", "NVIDIA Test GPU B"]
        assert details[0] == {
            "name": "NVIDIA Test GPU A",
            "memory_total_mb": 16384,
            "memory_used_mb": 4096,
            "memory_free_mb": 12288,
            "gpu_util_percent": 30,
            "mem_util_percent": 25,
        }
        assert details[1]["memory_total_mb"] == 6144

    def test_a_gpu_with_an_unreadable_value_is_skipped(self):
        assert self._details([{**self.GPU_A, "memory.total": "[N/A]"}]) == []

    def test_no_nvidia_smi_is_no_details(self):
        assert self._details(None) == []


def _accessor_patched(accessor):
    """Patch the accessor in the globals the worker's resolver actually reads.

    ``patch("worker_node...")`` targets whatever ``sys.modules["worker_node"]`` is NOW; a suite
    that reloads the module leaves ``WorkerNode`` (imported above) bound to the old globals.
    """
    return patch.dict(
        WorkerNode.resolve_knowledge_base.__globals__["resolve_knowledge_base_async"].__globals__,
        {"get_knowledge_base_async": accessor},
    )


class TestResolveKnowledgeBase:
    """#18122: the worker holds no private KnowledgeBase; it resolves the canonical one."""

    @pytest.fixture
    def worker(self):
        with patch("worker_node.get_redis_client", return_value=None):
            return WorkerNode()

    @pytest.mark.asyncio
    async def test_injected_kb_wins_and_accessor_is_not_called(self, worker):
        injected = MagicMock()
        worker.knowledge_base = injected
        accessor = AsyncMock()
        with _accessor_patched(accessor):
            assert await worker.resolve_knowledge_base() is injected
        accessor.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_otherwise_awaits_the_canonical_accessor(self, worker):
        canonical = MagicMock()
        accessor = AsyncMock(return_value=canonical)
        worker.knowledge_base = None
        with _accessor_patched(accessor):
            assert await worker.resolve_knowledge_base() is canonical
        accessor.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_unavailable_canonical_instance_raises(self, worker):
        worker.knowledge_base = None
        with _accessor_patched(AsyncMock(return_value=None)):
            with pytest.raises(RuntimeError, match="Knowledge base unavailable"):
                await worker.resolve_knowledge_base()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


@pytest.mark.asyncio
async def test_the_legacy_listener_does_not_claim_readiness():
    """Nothing publishes to the channel (#17290): the log must say so, not that the worker is listening."""
    pubsub = MagicMock()
    pubsub.subscribed = False
    log = MagicMock()
    with patch("worker_node.get_redis_client", return_value=None):
        worker = WorkerNode()
    worker.redis_client = MagicMock()
    worker.redis_client.pubsub.return_value = pubsub
    module_globals = WorkerNode.listen_for_tasks.__globals__

    with patch.dict(module_globals, {"logger": log}):
        await worker.listen_for_tasks()

    channel = module_globals["LEGACY_TASK_CHANNEL"]
    pubsub.subscribe.assert_called_once_with(channel)
    log.info.assert_not_called()
    log.warning.assert_called_once()
    assert "nothing publishes to it" in log.warning.call_args.args[0]
    assert channel in log.warning.call_args.args


@pytest.mark.asyncio
async def test_the_legacy_listener_waits_in_a_thread_and_takes_a_task(monkeypatch):
    """The event loop goes on while the synchronous client waits; a published task still reaches the worker."""
    monkeypatch.setattr(redis_subscription, "SUBSCRIPTION_WAIT_SECONDS", 0.05)
    pubsub = QueueSyncPubSub()
    with patch("worker_node.get_redis_client", return_value=None):
        worker = WorkerNode()
    worker.redis_client = MagicMock()
    worker.redis_client.pubsub.return_value = pubsub
    worker._process_and_respond = AsyncMock()

    listening = asyncio.create_task(worker.listen_for_tasks())
    try:
        await eventually(lambda: pubsub.channels, watch=listening)
        pubsub.put(json.dumps({"task_id": "t1"}))  # queued from the loop: it runs while the thread waits
        await eventually(lambda: worker._process_and_respond.await_count == 1, watch=listening)
    finally:
        listening.cancel()
        await asyncio.gather(listening, return_exceptions=True)

    worker._process_and_respond.assert_awaited_once_with({"task_id": "t1"})
    assert not pubsub.subscribed, "closed once its thread is done"


class _SlowSubscribe(QueueSyncPubSub):
    """Subscribes only when the test lets it, and notes the order of its steps."""

    def __init__(self):
        super().__init__()
        self.may_go_on = threading.Event()
        self.steps: list = []

    def subscribe(self, *channels):
        self.steps.append("subscribing")
        self.may_go_on.wait(timeout=10)
        super().subscribe(*channels)
        self.steps.append("subscribed")

    def close(self):
        super().close()
        self.steps.append("closed")


@pytest.mark.asyncio
async def test_the_legacy_listener_closes_its_subscription_when_cancelled_twice():
    """Cancelled while it subscribes, and again while it cleans up: closed all the same, after the thread's step."""
    pubsub = _SlowSubscribe()
    with patch("worker_node.get_redis_client", return_value=None):
        worker = WorkerNode()
    worker.redis_client = MagicMock()
    worker.redis_client.pubsub.return_value = pubsub

    def _is_closing():
        return any(task.get_name() == "worker-legacy-listener-close" for task in pending_background_tasks())

    listening = asyncio.create_task(worker.listen_for_tasks())
    try:
        await eventually(lambda: pubsub.steps, watch=listening)
        listening.cancel()
        await eventually(_is_closing)
        listening.cancel()
        await asyncio.gather(listening, return_exceptions=True)
        assert listening.cancelled()
        assert pubsub.steps == ["subscribing"], "not closed while the thread still subscribes"
    finally:
        pubsub.may_go_on.set()

    await eventually(lambda: "closed" in pubsub.steps)
    assert pubsub.steps == ["subscribing", "subscribed", "closed"]
