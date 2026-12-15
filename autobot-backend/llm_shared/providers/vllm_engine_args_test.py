# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The prefix-caching and speculation settings reach the vLLM engine arguments (#22809, #18301, #14214)."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from llm_shared.providers import vllm_engine_args as mod


def _store(saved=None):
    """The config manager the optimization API saves through; ``optimization.local`` holds *saved*."""
    stored = {"local": saved} if saved is not None else {}
    return SimpleNamespace(get=lambda key, default=None: stored if key == "optimization" else default)


@contextmanager
def _misc(saved=None, **kw):
    """The SSOT ``config.misc`` values and, separately, the saved settings -- two stores, faked apart."""
    base = {
        "vllm_prefix_caching": "true",
        "speculation_enabled": False,
        "speculation_draft_model": "",
        "speculation_num_tokens": "",
        "speculation_use_ngram": "",
    }
    ssot = SimpleNamespace(misc=SimpleNamespace(**{**base, **kw}))  # no ``get``: the real SSOT object has none
    with patch.object(mod, "config", ssot), patch.object(mod, "get_config_manager", lambda: _store(saved)):
        yield


@pytest.mark.parametrize("raw,expected", [("true", True), ("false", False), ("0", False), ("on", True)])
def test_prefix_caching_follows_ssot(raw, expected):
    with _misc(vllm_prefix_caching=raw):
        assert mod.optimization_engine_args({})["enable_prefix_caching"] is expected


def test_provider_entry_beats_ssot():
    with _misc(vllm_prefix_caching="true"):
        assert mod.optimization_engine_args({"enable_prefix_caching": False})["enable_prefix_caching"] is False


def test_speculation_off_sends_no_config():
    with _misc():
        assert "speculative_config" not in mod.optimization_engine_args({})


def test_draft_model_speculation():
    cfg = _misc(speculation_enabled=True, speculation_draft_model="tiny", speculation_num_tokens="3")
    with cfg:
        assert mod.speculative_config({}) == {"model": "tiny", "num_speculative_tokens": 3}


def test_ngram_speculation_defaults_token_count():
    cfg = _misc(speculation_enabled=True, speculation_use_ngram="true")
    with cfg:
        assert mod.speculative_config({}) == {"method": "ngram", "num_speculative_tokens": 5}


def test_enabled_with_nothing_to_draft_with_is_plain():
    with _misc(speculation_enabled=True):
        assert mod.speculative_config({}) is None


def test_provider_passes_args_to_llm(monkeypatch):
    from llm_shared.providers import vllm as vllm_mod

    seen = {}
    monkeypatch.setattr(vllm_mod, "VLLM_AVAILABLE", True)
    monkeypatch.setattr(vllm_mod, "LLM", lambda **kw: seen.update(kw))
    monkeypatch.setattr(mod, "get_config_manager", lambda: _store())  # nothing saved: the provider entry decides
    for value in (True, False):
        vllm_mod.VLLMProvider({"model": "m", "enable_prefix_caching": value})._create_vllm_instance()
        assert seen["enable_prefix_caching"] is value


def test_saved_optimization_settings_reach_the_engine_arguments():
    """The API stores ``optimization.local``; a saved ngram + token count and prefix-caching off take effect."""
    saved = {"speculation_enabled": True, "speculation_use_ngram": True, "speculation_num_tokens": 3}
    with _misc(saved={**saved, "vllm_prefix_caching": False}):
        args = mod.optimization_engine_args({})
    ngram = {"method": "ngram", "num_speculative_tokens": 3}
    assert args == {"enable_prefix_caching": False, "speculative_config": ngram}


def test_provider_entry_beats_saved_optimization_settings():
    with _misc(saved={"vllm_prefix_caching": False, "speculation_enabled": True}):
        assert mod.optimization_engine_args({"enable_prefix_caching": True, "speculation_enabled": False}) == {
            "enable_prefix_caching": True
        }
