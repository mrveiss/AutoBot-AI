# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23428: chat ``temperature`` / ``top_p`` have one env-backed home, ``config.llm_temperature`` / ``llm_top_p``.

Every consumer is checked against what it actually sends: the GUI chat request options, the ``LLMRequest`` that
``LLMService`` builds for a CHAT call, and the Ollama options built from ``LLMSettings``. The harness stubs
``services.llm_service``, so the genuine module is loaded and its ``LLMRequest`` replaced by a recorder.
"""

import asyncio
import importlib
from unittest.mock import MagicMock, patch

import pytest

from autobot_shared.ssot_config import MiscConfig, config
from autobot_shared.ssot_constants import ModelConfig
from chat_workflow import prompt_window
from llm_shared.models import LLMRequest, LLMSettings
from llm_shared.types import LLMType
from testkit.real_llm_service import load_real_llm_service

_llm_service_mod = load_real_llm_service()
_NAMES = ("AUTOBOT_LLM_TEMPERATURE", "LLM_TEMPERATURE", "AUTOBOT_LLM_TOP_P", "LLM_TOP_P")
_CHAT = [{"role": "user", "content": "hi"}]


class _Stop(Exception):
    """Raised by the recorder once the request is built."""


def _set_env(monkeypatch, **env: str) -> None:
    """Set only *env*, rebuild the SSOT misc config from it (no ``.env`` file), and install it as ``config.misc``."""
    for name in _NAMES:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    fresh = MiscConfig(_env_file=None)
    monkeypatch.setattr(config.misc, "llm_temperature", fresh.llm_temperature)
    monkeypatch.setattr(config.misc, "llm_top_p", fresh.llm_top_p)


def _service_request(task: LLMType = LLMType.CHAT) -> dict:
    seen: list = []

    def _build(**kwargs):
        seen.append(kwargs)
        raise _Stop

    with patch.object(_llm_service_mod, "LLMRequest", side_effect=_build), pytest.raises(_Stop):
        asyncio.run(_llm_service_mod.LLMService(registry=MagicMock()).chat(_CHAT, llm_type=task))
    return seen[0]


def _ollama_options() -> dict:
    models = importlib.import_module("llm_shared.models")
    executor = importlib.import_module("llm_shared.providers.ollama").OllamaRequestExecutor
    streaming = importlib.import_module("llm_shared.streaming").StreamingManager
    built = _service_request()  # the CHAT task default, as LLMService hands it to the request
    request = models.LLMRequest(messages=_CHAT, model_name="m", temperature=built["temperature"], top_p=built["top_p"])
    return executor(LLMSettings(_env_file=None), streaming()).build_request_data(request, "m", False)["options"]


def _sampling(source: dict) -> tuple:
    return source["temperature"], source["top_p"]


def _all_consumers() -> dict:
    settings = LLMSettings(_env_file=None)
    return {
        "chat_request_options": _sampling(prompt_window.chat_request_options("m")),
        "llm_service_chat_task": _sampling(_service_request()),
        "ollama_provider_options": _sampling(_ollama_options()),
        "llm_settings": (settings.temperature, settings.top_p),
    }


def _assert_all_send(consumers: dict, temperature: float, top_p: float) -> None:
    assert consumers == {name: (temperature, top_p) for name in consumers}, consumers


def test_both_chat_paths_send_the_same_sampling_by_default(monkeypatch):
    _set_env(monkeypatch)
    _assert_all_send(_all_consumers(), ModelConfig.DEFAULT_TEMPERATURE, ModelConfig.DEFAULT_TOP_P)


def test_the_task_default_is_read_at_call_time(monkeypatch):
    _set_env(monkeypatch)
    before = _service_request()["temperature"]
    monkeypatch.setattr(config.misc, "llm_temperature", 0.31)
    assert (before, _service_request()["temperature"]) == (ModelConfig.DEFAULT_TEMPERATURE, 0.31)


def test_a_non_chat_task_keeps_its_own_temperature_and_sends_no_task_top_p(monkeypatch):
    _set_env(monkeypatch, AUTOBOT_LLM_TEMPERATURE="0.55", AUTOBOT_LLM_TOP_P="0.55")
    built = _service_request(LLMType.CLASSIFICATION)
    assert built["temperature"] == 0.1 and "top_p" not in built


def test_a_callers_own_top_p_wins_over_the_chat_default(monkeypatch):
    _set_env(monkeypatch, AUTOBOT_LLM_TOP_P="0.4")
    seen: list = []

    def _build(**kwargs):
        seen.append(kwargs)
        raise _Stop

    with patch.object(_llm_service_mod, "LLMRequest", side_effect=_build), pytest.raises(_Stop):
        asyncio.run(_llm_service_mod.LLMService(registry=MagicMock()).chat(_CHAT, llm_type=LLMType.CHAT, top_p=0.2))
    assert seen[0]["top_p"] == 0.2  # CHAT carries a task top_p (0.4 here), so the caller guard is what is tested


@pytest.mark.parametrize("names", [("AUTOBOT_LLM_TEMPERATURE", "AUTOBOT_LLM_TOP_P"), ("LLM_TEMPERATURE", "LLM_TOP_P")])
def test_the_setting_and_its_deprecated_alias_both_reach_every_consumer(monkeypatch, names):
    temperature_name, top_p_name = names
    _set_env(monkeypatch, **{temperature_name: "0.25", top_p_name: "0.65"})
    _assert_all_send(_all_consumers(), 0.25, 0.65)


def test_the_ssot_name_wins_when_both_spellings_are_set(monkeypatch):
    _set_env(
        monkeypatch,
        AUTOBOT_LLM_TEMPERATURE="0.25",
        LLM_TEMPERATURE="1.5",
        AUTOBOT_LLM_TOP_P="0.65",
        LLM_TOP_P="0.1",
    )
    _assert_all_send(_all_consumers(), 0.25, 0.65)


def test_an_invalid_value_falls_back_to_the_default_and_logs(monkeypatch, caplog):
    _set_env(monkeypatch, AUTOBOT_LLM_TEMPERATURE="abc", AUTOBOT_LLM_TOP_P="nan")
    assert (config.llm_temperature, config.llm_top_p) == (ModelConfig.DEFAULT_TEMPERATURE, ModelConfig.DEFAULT_TOP_P)
    assert "Ignoring invalid AUTOBOT_LLM_TEMPERATURE" in caplog.text
    _assert_all_send(_all_consumers(), ModelConfig.DEFAULT_TEMPERATURE, ModelConfig.DEFAULT_TOP_P)


def test_llm_settings_alone_tolerates_an_invalid_value(monkeypatch):
    _set_env(monkeypatch, LLM_TEMPERATURE="abc")
    assert LLMSettings(_env_file=None).temperature == ModelConfig.DEFAULT_TEMPERATURE


def test_only_the_deprecated_spelling_logs_a_deprecation_warning(monkeypatch, caplog):
    from autobot_shared import ssot_llm_sampling
    from autobot_shared.logging_once import reset_log_once

    reset_log_once(ssot_llm_sampling.logger)
    _set_env(monkeypatch, LLM_TOP_P="0.5")
    assert "LLM_TOP_P is deprecated; set AUTOBOT_LLM_TOP_P" in caplog.text


def test_a_direct_llm_request_defaults_to_the_setting(monkeypatch):
    # An LLMRequest built outside LLMService reads the same home, not a constant (#23428).
    _set_env(monkeypatch, AUTOBOT_LLM_TEMPERATURE="0.33")
    assert LLMRequest(messages=_CHAT).temperature == 0.33


def _route_request(entry: str) -> dict:
    """The request ``LLMService.<entry>`` builds from the kwargs a ``/api/chat`` or ``/api/chat/stream`` turn passes."""
    from chat_workflow.reasoning_kwargs import chat_turn_request_kwargs

    seen: list = []

    def _build(**kwargs):
        seen.append(kwargs)
        raise _Stop

    async def _drive():
        call = getattr(_llm_service_mod.LLMService(registry=MagicMock()), entry)
        result = call(_CHAT, **chat_turn_request_kwargs(None, False, 0))
        if entry == "stream":
            async for _ in result:
                pass
        else:
            await result

    with patch.object(_llm_service_mod, "LLMRequest", side_effect=_build), pytest.raises(_Stop):
        asyncio.run(_drive())
    return seen[0]


@pytest.mark.parametrize("entry", ["chat", "stream"], ids=["api_chat", "api_chat_stream"])
def test_the_chat_routes_send_the_gui_paths_sampling_not_the_general_tier(monkeypatch, entry):
    _set_env(monkeypatch, AUTOBOT_LLM_TEMPERATURE="0.15", AUTOBOT_LLM_TOP_P="0.45")
    built, gui = _route_request(entry), _service_request(LLMType.CHAT)  # the GUI path asks for CHAT (llm_failover)
    assert built["llm_type"] is LLMType.CHAT
    assert _sampling(built) == _sampling(gui) == (0.15, 0.45)


def test_an_invalid_sampling_value_registers_its_logger_once_config_is_loaded(monkeypatch):
    """#23538 review: the stdlib logger was never registered, so the warning missed the backend log file."""
    import sys
    import types

    from autobot_shared import logging_manager, ssot_llm_sampling

    registered = []
    monkeypatch.setattr(logging_manager, "get_logger", lambda name, *a: registered.append(name))
    monkeypatch.setitem(sys.modules, "config", types.SimpleNamespace(config_manager=object()))
    assert ssot_llm_sampling.coerce_sampling("abc", 0.7, "t") == 0.7
    assert registered == [ssot_llm_sampling.__name__]
    registered.clear()
    monkeypatch.setitem(sys.modules, "config", types.SimpleNamespace())  # contrast: config still loading
    assert ssot_llm_sampling.coerce_sampling("abc", 0.7, "t") == 0.7
    assert registered == []
