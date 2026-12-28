# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Bedrock lists what the account can invoke, and resolves only real IDs (#22896).

boto3 is replaced in ``sys.modules`` by a stub whose control-plane client returns canned responses, so
the real ``build_boto3_client`` -> ``discover_model_ids`` -> ``list_models`` path runs.
"""

from __future__ import annotations

import sys
from unittest.mock import MagicMock

import pytest

from autobot_shared.ssot_claude_models import CLAUDE_BEDROCK_IDS, CLAUDE_SONNET
from autobot_shared.ssot_hosted_models import hosted_default_model
from llm_shared.models import LLMRequest
from llm_shared.providers.bedrock import BedrockProvider

_PROVIDER_GLOBALS = BedrockProvider._resolve_credentials.__globals__

_TEXT_MODEL = "amazon.nova-lite-v1:0"
_PROFILE_PAGE_1 = "us.anthropic.claude-profile-a"
_PROFILE_PAGE_2 = "global.anthropic.claude-profile-b"
_PROFILE_ONLY_MODEL = "anthropic.claude-profile-only-v1:0"
_PROFILE_ONLY_PROFILE = "us.anthropic.claude-profile-only-v1:0"
_IMAGE_PROFILE = "us.amazon.nova-canvas-v1:0"
_ARN = "arn:aws:bedrock:us-east-1::foundation-model/"


def _profile(profile_id: str, model_id: str, status: str = "ACTIVE") -> dict:
    return {"inferenceProfileId": profile_id, "status": status, "models": [{"modelArn": _ARN + model_id}]}


@pytest.fixture(autouse=True)
def _no_aws_environment(monkeypatch):
    for var in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_DEFAULT_REGION"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(BedrockProvider, "_load_credentials_from_vault", staticmethod(lambda: (None, None, None)))


def _control_plane(monkeypatch, **overrides) -> MagicMock:
    """A stub boto3 whose ``bedrock`` client answers like the control plane."""
    client = MagicMock()
    client.list_foundation_models.return_value = {
        "modelSummaries": [
            {"modelId": _TEXT_MODEL, "inferenceTypesSupported": ["ON_DEMAND"]},
            {"modelId": _PROFILE_ONLY_MODEL, "inferenceTypesSupported": ["INFERENCE_PROFILE"]},
        ]
    }
    client.list_inference_profiles.side_effect = [
        {"inferenceProfileSummaries": [_profile(_PROFILE_PAGE_1, _TEXT_MODEL)], "nextToken": "t"},
        {
            "inferenceProfileSummaries": [
                _profile(_PROFILE_PAGE_2, _TEXT_MODEL),
                _profile(_PROFILE_ONLY_PROFILE, _PROFILE_ONLY_MODEL),
                _profile("us.retired", _TEXT_MODEL, "INACTIVE"),
                _profile(_IMAGE_PROFILE, "amazon.nova-canvas-v1:0"),
            ]
        },
    ]
    for name, value in overrides.items():
        setattr(client, name, value)
    boto3_module = MagicMock()
    boto3_module.client.return_value = client
    monkeypatch.setitem(sys.modules, "boto3", boto3_module)
    return client


async def test_list_models_returns_text_on_demand_models_and_every_profile_page(monkeypatch):
    client = _control_plane(monkeypatch)

    models = await BedrockProvider(settings={}).list_models()

    assert models == [_TEXT_MODEL, _PROFILE_PAGE_1, _PROFILE_PAGE_2, _PROFILE_ONLY_PROFILE]
    client.list_foundation_models.assert_called_once_with(byOutputModality="TEXT")
    assert client.list_inference_profiles.call_args_list[1].kwargs == {"nextToken": "t"}


async def test_a_profile_with_no_text_model_behind_it_is_not_listed(monkeypatch):
    _control_plane(monkeypatch)

    models = await BedrockProvider(settings={}).list_models()

    assert _IMAGE_PROFILE not in models


async def test_a_profile_whose_model_is_inference_profile_only_is_kept(monkeypatch):
    _control_plane(monkeypatch)

    assert _PROFILE_ONLY_PROFILE in await BedrockProvider(settings={}).list_models()


async def test_an_inference_profile_only_model_is_not_listed_as_a_bare_id(monkeypatch):
    _control_plane(monkeypatch)

    assert _PROFILE_ONLY_MODEL not in await BedrockProvider(settings={}).list_models()


async def test_an_unreachable_or_unconfigured_account_lists_nothing(monkeypatch):
    _control_plane(
        monkeypatch, list_foundation_models=MagicMock(side_effect=RuntimeError("Unable to locate credentials"))
    )

    assert await BedrockProvider(settings={}).list_models() == []


async def test_a_missing_boto3_lists_nothing(monkeypatch):
    monkeypatch.setitem(sys.modules, "boto3", None)

    assert await BedrockProvider(settings={}).list_models() == []


async def test_a_missing_default_is_logged_and_never_replaced(monkeypatch):
    _control_plane(monkeypatch)
    warning = MagicMock()
    monkeypatch.setitem(_PROVIDER_GLOBALS, "logger", MagicMock(warning=warning, info=MagicMock(), debug=MagicMock()))

    models = await BedrockProvider(settings={}).list_models()

    assert hosted_default_model("bedrock") not in models
    assert any(hosted_default_model("bedrock") in str(call.args) for call in warning.call_args_list)


async def test_a_discovered_model_or_profile_id_resolves_to_itself():
    provider = BedrockProvider(settings={})
    for discovered in (_TEXT_MODEL, _PROFILE_PAGE_1, _PROFILE_PAGE_2):
        assert await provider._resolve_model_id(discovered) == discovered


async def test_a_current_claude_name_resolves_through_the_one_map():
    assert await BedrockProvider(settings={})._resolve_model_id(CLAUDE_SONNET) == CLAUDE_BEDROCK_IDS[CLAUDE_SONNET]


async def test_a_short_alias_from_the_retired_table_is_rejected_naming_the_discovered_ids(monkeypatch):
    _control_plane(monkeypatch)

    with pytest.raises(ValueError, match="claude-3-haiku") as raised:
        await BedrockProvider(settings={})._resolve_model_id("claude-3-haiku")

    assert _TEXT_MODEL in str(raised.value) and _PROFILE_PAGE_1 in str(raised.value)


def test_the_hosted_default_is_a_real_id_not_an_alias():
    assert "." in hosted_default_model("bedrock")


async def test_an_unknown_alias_returns_an_error_response_not_a_raise(monkeypatch):
    _control_plane(monkeypatch)
    request = LLMRequest(messages=[{"role": "user", "content": "hi"}], model_name="claude-3-haiku")

    response = await BedrockProvider(settings={})._chat_completion_impl(request)

    assert response.content == "" and "claude-3-haiku" in response.error


async def test_an_empty_discovery_message_blames_discovery_not_the_alias(monkeypatch):
    _control_plane(monkeypatch, list_foundation_models=MagicMock(side_effect=RuntimeError("down")))

    with pytest.raises(ValueError, match="discovery failed or returned no models"):
        await BedrockProvider(settings={})._resolve_model_id("claude-3-haiku")


async def test_an_unknown_alias_in_a_stream_raises_the_redacted_runtime_error(monkeypatch):
    _control_plane(monkeypatch)
    request = LLMRequest(messages=[{"role": "user", "content": "hi"}], model_name="claude-3-haiku")

    with pytest.raises(RuntimeError, match="claude-3-haiku"):
        async for _ in BedrockProvider(settings={}).stream_completion(request):
            pass
