# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Discover the models a Bedrock account can invoke (#22896).

Replaces the hardcoded model table: the Bedrock control plane is asked which foundation models
output text (those run on demand are listed bare), and which inference profiles exist. The calls go through the client
``bedrock_credentials.build_boto3_client`` builds, the same one ``BedrockProvider.is_available`` uses;
that egress is declared in ``autobot_shared/declared_egress.py``.
"""

from __future__ import annotations

from typing import Any

#: Control-plane request filters and the response keys they read.
_OUTPUT_MODALITY = "TEXT"
_INFERENCE_TYPE = "ON_DEMAND"
_PROFILE_ACTIVE = "ACTIVE"


def _text_models(client: Any) -> tuple[list[str], set[str]]:
    """(on-demand IDs, every text model ID) from one text-output listing.

    Claude 3.7 and later advertise only ``INFERENCE_PROFILE``: they are not invocable as a bare ID, but
    the profiles that route to them are, so they belong in the join set and not in the direct list.
    """
    response = client.list_foundation_models(byOutputModality=_OUTPUT_MODALITY)
    summaries = [m for m in response.get("modelSummaries", []) if m.get("modelId")]
    direct = [m["modelId"] for m in summaries if _INFERENCE_TYPE in m.get("inferenceTypesSupported", [])]
    return direct, {m["modelId"] for m in summaries}


def _profile_has_text_model(summary: dict[str, Any], text_model_ids: set[str]) -> bool:
    """True when a profile routes to at least one of the text foundation models, on demand or not."""
    arns = (m.get("modelArn", "") for m in summary.get("models", []))
    return any(arn.rsplit("/", 1)[-1] in text_model_ids for arn in arns)


def _inference_profile_ids(client: Any, text_model_ids: set[str]) -> list[str]:
    """Active inference profiles backed by a text model, following the pagination token to the end."""
    ids: list[str] = []
    kwargs: dict[str, Any] = {}
    while True:
        response = client.list_inference_profiles(**kwargs)
        for summary in response.get("inferenceProfileSummaries", []):
            if summary.get("status", _PROFILE_ACTIVE) != _PROFILE_ACTIVE or not summary.get("inferenceProfileId"):
                continue
            if _profile_has_text_model(summary, text_model_ids):
                ids.append(summary["inferenceProfileId"])
        token = response.get("nextToken")
        if not token:
            return ids
        kwargs = {"nextToken": token}


def discover_model_ids(client: Any) -> list[str]:
    """Model IDs then profile IDs the account can invoke, de-duplicated, order kept.

    A profile with no text model behind it (an image or embedding profile) is not listed.
    """
    direct, text_model_ids = _text_models(client)
    return list(dict.fromkeys(direct + _inference_profile_ids(client, text_model_ids)))


def default_is_missing(default: str, discovered: list[str]) -> bool:
    """True when *default* is a full ID the account cannot see (a bare name is rejected at resolution instead)."""
    return "." in default and default not in discovered
