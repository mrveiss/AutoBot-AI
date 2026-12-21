# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The local vLLM engine's sampling params use the one named unset ``top_p`` default (#23502)."""

from __future__ import annotations

from unittest.mock import patch

from llm_shared.models import VLLM_UNSET_TOP_P
from llm_shared.providers import vllm as mod


def _params(**kwargs) -> dict:
    with patch.object(mod, "SamplingParams", lambda **kw: kw):
        return mod.VLLMProvider._create_sampling_params(object(), **kwargs)


def test_an_unset_top_p_is_the_named_vllm_default():
    assert _params()["top_p"] == VLLM_UNSET_TOP_P == 0.95


def test_an_explicit_top_p_is_passed_through():
    assert _params(top_p=0.3)["top_p"] == 0.3
