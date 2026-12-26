# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23428 review fixes: a canonical name beats a legacy name across sources, the response-cache key carries the
effective ``top_p``, and Ollama honours a ``top_p`` the request supplied (else ``settings.top_p``)."""

import asyncio
import importlib
from unittest.mock import AsyncMock, MagicMock

import pytest

from autobot_shared.ssot_config import MiscConfig, config
from llm_shared.models import UNSET_TOP_P, LLMRequest, LLMSettings
from llm_shared.providers.openai import OpenAIProvider
from services.llm_response_cache_mixin import LLMResponseCacheMixin

_NAMES = ("AUTOBOT_LLM_TEMPERATURE", "LLM_TEMPERATURE", "AUTOBOT_LLM_TOP_P", "LLM_TOP_P")
_MSGS = [{"role": "user", "content": "hi"}]


def _dotenv(tmp_path, text: str) -> str:
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    return str(path)


def _read(model: str, env_file: str) -> tuple:
    if model == "misc":
        built = MiscConfig(_env_file=env_file)
        return built.llm_temperature, built.llm_top_p
    built = LLMSettings(_env_file=env_file)
    return built.temperature, built.top_p


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in _NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize("model", ["misc", "llm_settings"])
def test_a_canonical_name_in_dotenv_beats_a_legacy_name_in_the_process_env(monkeypatch, tmp_path, model):
    monkeypatch.setenv("LLM_TEMPERATURE", "1.5")
    monkeypatch.setenv("LLM_TOP_P", "0.1")
    env_file = _dotenv(tmp_path, "AUTOBOT_LLM_TEMPERATURE=0.25\nAUTOBOT_LLM_TOP_P=0.65\n")
    assert _read(model, env_file) == (0.25, 0.65)


@pytest.mark.parametrize("model", ["misc", "llm_settings"])
def test_a_canonical_name_in_the_process_env_beats_a_legacy_name_in_dotenv(monkeypatch, tmp_path, model):
    monkeypatch.setenv("AUTOBOT_LLM_TEMPERATURE", "0.25")
    monkeypatch.setenv("AUTOBOT_LLM_TOP_P", "0.65")
    env_file = _dotenv(tmp_path, "LLM_TEMPERATURE=1.5\nLLM_TOP_P=0.1\n")
    assert _read(model, env_file) == (0.25, 0.65)


@pytest.mark.parametrize("model", ["misc", "llm_settings"])
def test_a_legacy_name_alone_is_honoured_from_dotenv_and_from_the_process_env(monkeypatch, tmp_path, model):
    assert _read(model, _dotenv(tmp_path, "LLM_TEMPERATURE=0.4\nLLM_TOP_P=0.5\n")) == (0.4, 0.5)
    monkeypatch.setenv("LLM_TEMPERATURE", "0.3")
    monkeypatch.setenv("LLM_TOP_P", "0.6")
    assert _read(model, _dotenv(tmp_path, "")) == (0.3, 0.6)


def test_llm_settings_reads_the_project_root_dotenv_first_then_the_cwd_one():
    from autobot_shared.paths import project_root

    assert LLMSettings.model_config["env_file"] == (str(project_root() / ".env"), ".env")


def test_a_canonical_name_in_the_root_dotenv_beats_a_legacy_process_name_when_the_cwd_dotenv_lacks_it(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("LLM_TOP_P", "0.1")
    root = _dotenv(tmp_path, "AUTOBOT_LLM_TOP_P=0.65\n")
    cwd = tmp_path / "backend.env"
    cwd.write_text("OLLAMA_PORT=11434\n", encoding="utf-8")
    assert LLMSettings(_env_file=(root, str(cwd))).top_p == 0.65  # the same value config.llm_top_p resolves


def _cache_keys(**request_fields) -> dict:
    """The key fields ``_check_response_cache`` hands the cache for a request carrying *request_fields*.

    The key generator is a recorder owned by this test, so the result never depends on whether
    ``llm_shared.cache`` is the real module or a session stub in ``conftest.py`` (#23428, #18529).
    """
    seen: list[dict] = []
    cache = MagicMock()
    cache.generate_cache_key = lambda **kw: seen.append(kw) or f"key-{len(seen)}"
    cache.get = AsyncMock(return_value=None)
    service = LLMResponseCacheMixin()
    service._response_cache = cache
    service._is_cacheable = lambda *args: True
    request = LLMRequest(messages=_MSGS, model_name="m", temperature=0.2, max_tokens=100, **request_fields)
    provider = MagicMock(provider_name="p", answers_with=lambda _request: ("m", ""))
    resolve = AsyncMock(return_value=(provider, None))
    asyncio.run(service._check_response_cache(request, resolve, True, 0.0))
    assert len(seen) == 1, "the mixin builds exactly one cache key per lookup"
    return seen[0]


def test_requests_differing_only_in_top_p_get_different_cache_keys():
    first, second = _cache_keys(top_p=0.5), _cache_keys(top_p=0.6)
    assert (first["top_p"], second["top_p"]) == (0.5, 0.6)
    assert {k: v for k, v in first.items() if k != "top_p"} == {k: v for k, v in second.items() if k != "top_p"}


def test_identical_sampling_requests_share_a_cache_key_and_an_unset_top_p_never_equals_an_explicit_one(monkeypatch):
    assert _cache_keys(top_p=0.5) == _cache_keys(top_p=0.5)
    monkeypatch.setattr(config.misc, "llm_top_p", 0.77)
    assert _cache_keys()["top_p"] is None  # providers resolve unset differently (OpenAI-compatible sends 1.0)
    assert _cache_keys() != _cache_keys(top_p=0.77)


def _ollama_top_p(**request_fields) -> float:
    executor = importlib.import_module("llm_shared.providers.ollama").OllamaRequestExecutor
    streaming = importlib.import_module("llm_shared.streaming").StreamingManager
    request = LLMRequest(messages=_MSGS, model_name="m", **request_fields)
    settings = LLMSettings(_env_file=None)
    return executor(settings, streaming()).build_request_data(request, "m", False)["options"]["top_p"]


def test_a_supplied_top_p_reaches_the_ollama_options(monkeypatch):
    monkeypatch.setattr(config.misc, "llm_top_p", 0.9)
    assert _ollama_top_p(top_p=0.33) == 0.33


def test_an_unset_top_p_sends_settings_top_p_to_ollama_and_1_0_to_openai_compatible(monkeypatch):
    monkeypatch.setattr(config.misc, "llm_top_p", 0.61)
    assert _ollama_top_p() == 0.61
    provider = OpenAIProvider(settings={"api_key": "k"})
    params = provider._build_params(LLMRequest(messages=_MSGS), "gpt-4o")
    assert params["top_p"] == UNSET_TOP_P == 1.0
    assert provider._build_params(LLMRequest(messages=_MSGS, top_p=0.2), "gpt-4o")["top_p"] == 0.2
