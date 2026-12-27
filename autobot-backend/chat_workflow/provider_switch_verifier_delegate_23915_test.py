# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The chat turn's verifier stays on local providers, and delegation is refused while the switch is set (#23915)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from autobot_shared import pre_action_verifier_guard as guard
from chat_workflow import delegation, verifier_flag
from services import llm_provider_switch
from services.llm_default_route import ProviderTurnRefused
from services.llm_provider_switch import SWITCH_KEY, SWITCH_UNREADABLE
from testkit.provider_switch_fakes import redis, store

pytestmark = pytest.mark.asyncio


def _switched(monkeypatch, provider: str | None, *, down: bool = False) -> None:
    data = {SWITCH_KEY: f'{{"provider": "{provider}", "model": ""}}'} if provider else {}
    monkeypatch.setattr(llm_provider_switch, "_SHARED", store(redis(data, down=down)))


def _verifier_over(monkeypatch, *registered: str, down: tuple = ()) -> list[str]:
    """Register *registered* for the verifier, *down* unavailable; return the names it sends the call to."""
    sent: list[str] = []

    async def get_provider(name):
        return None if name in down else SimpleNamespace(provider_name=name)

    async def chat(provider, *_args, **_kwargs):
        sent.append(provider.provider_name)
        return SimpleNamespace(content="0.0", model="m")

    registry = SimpleNamespace(list_providers=lambda: [{"name": n} for n in registered], get_provider=get_provider)
    monkeypatch.setattr("llm_shared.provider_registry.get_provider_registry", lambda: registry)
    monkeypatch.setattr(guard, "chat_within_deadline", chat)
    monkeypatch.setattr(guard, "VERIFIER_ENABLED", True)
    monkeypatch.setattr(guard, "pre_action_verifier_enabled", lambda: True)
    monkeypatch.setattr(verifier_flag, "audit_verifier_degraded", AsyncMock())
    return sent


async def _reading() -> dict:
    return await verifier_flag._read({"name": "execute_command", "params": {"command": "ls"}}, None)


@pytest.mark.parametrize("switch", ["ollama", "vllm", None])
async def test_the_chat_verifier_sends_nothing_to_a_hosted_provider(monkeypatch, switch):
    _switched(monkeypatch, switch)
    sent = _verifier_over(monkeypatch, "openai", "custom_openai", "anthropic", "ollama")

    await _reading()

    assert sent == ["ollama"]


@pytest.mark.parametrize(("down", "used"), [((), "ollama"), (("vllm",), "ollama"), (("ollama",), "vllm")])
async def test_the_chat_verifier_takes_the_first_available_local_provider(monkeypatch, down, used):
    sent = _verifier_over(monkeypatch, "openai", "ollama", "vllm", down=down)

    await _reading()

    assert sent == [used]


@pytest.mark.parametrize(
    ("registered", "down"),
    [(("openai", "anthropic", "unheard_of"), ()), (("openai", "ollama", "vllm"), ("ollama", "vllm"))],
)
async def test_with_only_hosted_providers_available_the_call_is_not_read_and_says_so(monkeypatch, registered, down):
    sent = _verifier_over(monkeypatch, *registered, down=down)

    reading = await _reading()

    assert sent == []
    assert reading["degradation"] == "no_provider"


@pytest.mark.parametrize("engine", ["claude_code", "internal"])
@pytest.mark.parametrize("provider", ["ollama", "openai"])
async def test_a_delegated_task_is_refused_while_a_switch_is_set(monkeypatch, engine, provider):
    runner = AsyncMock(return_value="done")
    monkeypatch.setitem(delegation._ENGINES, engine, runner)
    _switched(monkeypatch, provider)

    with pytest.raises(ProviderTurnRefused, match=f"was switched to {provider}, which .*Nothing was sent"):
        await delegation.run_delegated_subtask("t", engine=engine)

    runner.assert_not_awaited()


async def test_an_unreadable_switch_refuses_a_delegate_call(monkeypatch):
    runner = AsyncMock(return_value="done")
    monkeypatch.setitem(delegation._ENGINES, "claude_code", runner)
    _switched(monkeypatch, None, down=True)
    results: list = []

    with pytest.raises(ProviderTurnRefused) as refused:
        _ = [message async for message in delegation.run_delegation_call("t", {}, None, results)]

    assert str(refused.value) == SWITCH_UNREADABLE
    assert results == []
    runner.assert_not_awaited()


async def test_delegation_works_again_once_the_switch_is_cleared(monkeypatch):
    runner = AsyncMock(return_value="done")
    monkeypatch.setitem(delegation._ENGINES, "claude_code", runner)
    _switched(monkeypatch, "openai")
    with pytest.raises(ProviderTurnRefused):
        await delegation.run_delegated_subtask("t")

    await llm_provider_switch.shared_switch_store().clear()

    assert await delegation.run_delegated_subtask("t") == "done"
    runner.assert_awaited_once()
