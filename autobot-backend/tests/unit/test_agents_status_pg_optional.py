# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Unit tests for the PG-optional /api/agents/status endpoint (#10511, #10526).

Verifies:
- _fallback_agents_from_registry() returns valid AgentStatusItem-shaped dicts
  when called without a Postgres session (defensive fallback).
- Agent type mapping (_ORCH_TYPE_MAP) covers all default agent types.
- The AdapterRegistry contract that _init_llm_adapters relies on.
"""

from __future__ import annotations

import sys
import types
from typing import Any
from unittest.mock import MagicMock

from llm_shared.adapters.anthropic_adapter import AnthropicAdapter
from llm_shared.adapters.base import AdapterConfig
from llm_shared.adapters.groq_adapter import GroqAdapter
from llm_shared.adapters.ollama_adapter import OllamaAdapter
from llm_shared.adapters.openai_adapter import OpenAIAdapter
from tests.test_singleton_thread_safety import _real_adapter_registry_cls

# ---------------------------------------------------------------------------
# Minimal stub helpers (avoid importing the full FastAPI app graph)
# ---------------------------------------------------------------------------


def _make_stub(name: str, **attrs: Any) -> types.ModuleType:
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    sys.modules.setdefault(name, mod)
    return mod


# ---------------------------------------------------------------------------
# Tests: _fallback_agents_from_registry
# ---------------------------------------------------------------------------


class TestFallbackAgentsFromRegistry:
    """_fallback_agents_from_registry must return valid status dicts without PG."""

    def _import_func(self, attr_name: str):
        """Import one attribute from api/agent_org.py by path (#15251).

        Loads the module by file location rather than ``import api.agent_org``
        so the heavy FastAPI/SQLAlchemy import graph is only paid for at call
        time, not at collection time. Raises rather than returning ``None`` on
        any failure: a helper that silently resolves to nothing masks the
        defect that caused it (#15251) instead of surfacing it.
        """
        _make_stub("autobot_shared.logging_manager", get_logger=MagicMock(return_value=MagicMock()))
        import importlib.util
        from pathlib import Path

        # This file is autobot-backend/tests/unit/test_agents_status_pg_optional.py,
        # so autobot-backend is parents[2] -- parents[3] is the repo root and never
        # contained an api/ directory, which made every prior call inert.
        module_path = Path(__file__).resolve().parents[2] / "api" / "agent_org.py"
        if not module_path.is_file():
            raise ImportError(f"api/agent_org.py not found at {module_path}")

        spec = importlib.util.spec_from_file_location("_agent_org_mod", module_path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Could not build an import spec for {module_path}")

        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        if not hasattr(module, attr_name):
            raise AttributeError(f"api/agent_org.py has no attribute {attr_name!r}")
        return getattr(module, attr_name)

    def test_import_func_resolves_the_real_module(self):
        """_import_func must actually import api/agent_org.py, not return None (#15251).

        Exercises the real module's own ``_fallback_agents_from_registry`` and
        ``_ORCH_TYPE_MAP`` rather than the class's local reimplementations
        below, so a divergence between the two would be caught here.
        """
        fallback_fn = self._import_func("_fallback_agents_from_registry")
        orch_map = self._import_func("_ORCH_TYPE_MAP")

        assert callable(fallback_fn)
        assert orch_map == {
            "research": "analyzer",
            "librarian": "analyzer",
            "system_commands": "executor",
            "orchestrator": "orchestrator",
        }

        agents = fallback_fn()
        assert isinstance(agents, list)

    def test_fallback_returns_list(self):
        """_fallback_agents_from_registry must return a non-empty list."""
        from orchestration.agent_registry import AgentCapabilityRegistry

        registry = AgentCapabilityRegistry(initialize_defaults=True)
        agents = registry.get_all()
        assert len(agents) >= 4, "Expected at least 4 default agents"

    def test_fallback_shapes(self):
        """The real fallback builder's items, fed through the real ``with_feed``, are status-shaped.

        Runs the module's own ``_fallback_agents_from_registry`` (not a local dict), so a change
        to the fields it builds fails here. The route-level wiring to the feed helper is
        asserted in ``tests/api/test_agent_status_17514.py`` (#21270).
        """
        from services.agent_activity_feed import with_feed

        fallback_fn = self._import_func("_fallback_agents_from_registry")
        agents = fallback_fn()
        assert agents, "the default registry must yield agents"
        required_keys = {
            "id",
            "name",
            "type",
            "status",
            "recentTasks",
            "activityTimeline",
            "activityWindowStart",
        }
        for agent in agents:
            item = with_feed(agent, None)
            assert required_keys == set(item.keys()), f"Wrong keys for {agent['id']}"
            assert item["recentTasks"] is None and item["activityTimeline"] is None
            assert item["activityWindowStart"] is None
            assert item["type"] in {"analyzer", "executor", "orchestrator", "worker"}

    def test_orch_type_map_covers_defaults(self):
        """All default agent types appear in _ORCH_TYPE_MAP or fall back to 'worker'."""
        from orchestration.agent_registry import AgentCapabilityRegistry

        orch_map = self._import_func("_ORCH_TYPE_MAP")
        valid_types = {"analyzer", "executor", "orchestrator", "worker"}

        registry = AgentCapabilityRegistry(initialize_defaults=True)
        for profile in registry.get_all().values():
            mapped = orch_map.get(profile.agent_type, "worker")
            assert mapped in valid_types, f"Unexpected type '{mapped}' for {profile.agent_id}"


# ---------------------------------------------------------------------------
# Tests: AdapterRegistry population (#10526)
#
# The conftest stubs llm_shared.adapters.registry, so the real class is loaded
# from its file (a fresh module, and with it a fresh singleton, per call).
# ---------------------------------------------------------------------------


class TestAdapterRegistryContract:
    """The AdapterRegistry contract that _init_llm_adapters relies on (#10526)."""

    def test_registry_starts_empty(self):
        """Registry starts empty — this was the root cause of #10526."""
        assert _real_adapter_registry_cls()().list_adapters() == []

    def test_register_ollama_and_list(self):
        """Registering an Ollama adapter produces a non-empty list."""
        registry = _real_adapter_registry_cls()()
        registry.register(OllamaAdapter())
        assert registry.list_adapters() == [{"type": "ollama", "enabled": True, "priority": 0}]

    def test_register_multiple_adapters(self):
        """Multiple adapter types are independently registered and listed."""
        registry = _real_adapter_registry_cls()()
        for adapter in (OllamaAdapter(), OpenAIAdapter(), AnthropicAdapter(), GroqAdapter()):
            registry.register(adapter)
        listed = [entry["type"] for entry in registry.list_adapters()]
        assert listed == ["ollama", "openai_api", "anthropic_api", "groq_api"]

    def test_disabled_adapter_listed_correctly(self):
        """Disabled adapters appear in list_adapters with enabled=False."""
        registry = _real_adapter_registry_cls()()
        registry.register(OllamaAdapter(AdapterConfig(adapter_type="ollama", enabled=False, priority=3)))
        assert registry.list_adapters() == [{"type": "ollama", "enabled": False, "priority": 3}]
