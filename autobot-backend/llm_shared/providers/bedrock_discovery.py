# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Discover the models a Bedrock account can invoke (#22896).

Replaces the hardcoded model table: the Bedrock control plane is asked which foundation models
output text and run on demand, and which inference profiles exist. The calls go through the client
``bedrock_credentials.build_boto3_client`` builds, the same one ``BedrockProvider.is_available`` uses;
that egress is declared in ``autobot_shared/declared_egress.py``.
"""

from __future__ import annotations

from typing import Any

#: Control-plane request filters and the response keys they read.
_OUTPUT_MODALITY = "TEXT"
_INFERENCE_TYPE = "ON_DEMAND"
_PROFILE_ACTIVE = "ACTIVE"


def _foundation_model_ids(client: Any) -> list[str]:
    """Foundation models that output text and can be invoked on demand."""
    response = client.list_foundation_models(byOutputModality=_OUTPUT_MODALITY, byInferenceType=_INFERENCE_TYPE)
    return [m["modelId"] for m in response.get("modelSummaries", []) if m.get("modelId")]


def _inference_profile_ids(client: Any) -> list[str]:
    """Active inference profiles, following the pagination token to the end."""
    ids: list[str] = []
    kwargs: dict[str, Any] = {}
    while True:
        response = client.list_inference_profiles(**kwargs)
        for summary in response.get("inferenceProfileSummaries", []):
            if summary.get("status", _PROFILE_ACTIVE) == _PROFILE_ACTIVE and summary.get("inferenceProfileId"):
                ids.append(summary["inferenceProfileId"])
        token = response.get("nextToken")
        if not token:
            return ids
        kwargs = {"nextToken": token}


def discover_model_ids(client: Any) -> list[str]:
    """Model IDs then profile IDs the account can invoke, de-duplicated, order kept."""
    return list(dict.fromkeys(_foundation_model_ids(client) + _inference_profile_ids(client)))


def default_is_missing(default: str, discovered: list[str]) -> bool:
    """True when *default* is a full ID the account cannot see (a bare name is rejected at resolution instead)."""
    return "." in default and default not in discovered
