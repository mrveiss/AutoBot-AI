# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a package needs to use the model service and to change what its callers share (#17459)."""

import inspect
import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from autobot_shared.plugin_attribution import registering_for_plugin
from autobot_shared.plugin_sdk.capabilities import CapabilityChecker, CapabilityError, PluginCapability
from services.llm_provider_switch import SWITCH_KEY
from testkit.provider_switch_fakes import llm_service, redis, registry, store
from testkit.real_llm_service import load_real_llm_service

_NAME = "cap_model"
#: Each method that changes what every caller shares, with its arguments.
_CHANGES = {
    "switch_provider": ("beta",),
    "clear_provider_switch": (),
    "set_conversation_provider": ("c1", "beta"),
    "clear_conversation_provider": ("c1",),
    "clear_cache": (True, False),
}


@pytest.fixture(autouse=True)
def _clean():
    CapabilityChecker().clear()
    yield
    CapabilityChecker().clear()


class _Shared:
    """The real service over a stored switch, one pinned conversation and a cache."""

    def __init__(self) -> None:
        self.data = {SWITCH_KEY: json.dumps({"provider": "alpha", "model": ""})}
        self.providers = registry()
        self.providers.pins["c1"] = "alpha"
        self.cleared: list[int] = []
        self.service = llm_service(load_real_llm_service(), self.providers, switch_store=store(redis(self.data)))
        self.service._response_cache = SimpleNamespace(clear_l1=self._clear_l1)

    def _clear_l1(self) -> int:
        self.cleared.append(1)
        return 1

    def state(self) -> tuple:
        return dict(self.data), dict(self.providers.pins), len(self.cleared)

    async def change(self, method: str) -> None:
        result = getattr(self.service, method)(*_CHANGES[method])
        if inspect.isawaitable(result):
            await result


def test_the_model_calls_are_base_services() -> None:
    service = load_real_llm_service().LLMService
    for name in ("chat", "stream", "chat_optimized"):
        assert hasattr(getattr(service, name), "__wrapped__"), name


@pytest.mark.parametrize("method", list(_CHANGES))
@pytest.mark.asyncio
async def test_a_package_without_agent_admin_changes_nothing_shared(method) -> None:
    shared = _Shared()
    before = shared.state()
    await CapabilityChecker().admit(_NAME, [PluginCapability.LLM_CALL], trusted=True)

    with registering_for_plugin(_NAME), pytest.raises(CapabilityError):
        await shared.change(method)

    assert shared.state() == before


@pytest.mark.parametrize("caller", [None, _NAME], ids=["base", "granted package"])
@pytest.mark.parametrize("method", list(_CHANGES))
@pytest.mark.asyncio
async def test_the_base_and_a_granted_package_may_change_it(method, caller) -> None:
    shared = _Shared()
    before = shared.state()
    await CapabilityChecker().admit(_NAME, [PluginCapability.AGENT_ADMIN], trusted=True)

    with registering_for_plugin(caller) if caller else nullcontext():
        await shared.change(method)

    assert shared.state() != before
