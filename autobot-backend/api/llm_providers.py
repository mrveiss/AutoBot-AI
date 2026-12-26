# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
LLM Provider Switching API endpoints (Issue #536).

Provides runtime provider switching, provider listing, and per-provider testing.
"""

import json
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse

from api.schemas_common import DataResponse
from api.schemas_llm_providers import LLMProviderListData, LLMProviderSwitchData, LLMProviderTestData
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_redis_client
from llm_shared.fallback_chain import get_fallback_chain_manager
from services.llm_provider_switch import (
    SWITCH_DISABLED,
    SWITCH_NOT_SAVED,
    SwitchStoreDisabled,
    SwitchStoreUnavailable,
)
from services.llm_service import get_llm_service

logger = get_logger(__name__)

router = APIRouter()


@router.post("/switch", response_model=DataResponse[LLMProviderSwitchData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="switch_llm_provider",
    error_code_prefix="LLM_PROVIDERS",
)
async def switch_llm_provider(
    switch_data: dict,
    admin_check: bool = Depends(check_admin_permission),
):
    """Switch the provider default requests go to, for every worker, until cleared.

    The main turn of the chat workflow does not follow the switch yet. Refused with 409 where Redis is
    disabled by configuration, and with 503 when the setting cannot be saved.

    Body: {"provider": "openai", "model": "<model-name>", "validate": true}
    See ModelConstants.DEFAULT_OPENAI_MODEL for the default OpenAI model.
    """
    provider = switch_data.get("provider")
    if not provider:
        raise HTTPException(status_code=400, detail="provider is required")
    llm = get_llm_service()
    try:
        result = await llm.switch_provider(
            provider,
            model=switch_data.get("model", ""),
            validate=switch_data.get("validate", False),
        )
    except SwitchStoreDisabled as exc:
        raise HTTPException(status_code=409, detail=SWITCH_DISABLED) from exc
    except SwitchStoreUnavailable as exc:
        raise HTTPException(status_code=503, detail=SWITCH_NOT_SAVED) from exc
    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return JSONResponse(status_code=200, content=result)


@router.delete("/switch", response_model=DataResponse[LLMProviderSwitchData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="clear_llm_provider_switch",
    error_code_prefix="LLM_PROVIDERS",
)
async def clear_llm_provider_switch(
    admin_check: bool = Depends(check_admin_permission),
):
    """Clear the provider switch: default requests return to the configured default."""
    try:
        await get_llm_service().clear_provider_switch()
    except SwitchStoreUnavailable as exc:
        raise HTTPException(status_code=503, detail=SWITCH_NOT_SAVED) from exc
    return JSONResponse(status_code=200, content={"success": True, "provider": "", "model": ""})


@router.get("/providers", response_model=DataResponse[LLMProviderListData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_llm_providers",
    error_code_prefix="LLM_PROVIDERS",
)
async def list_llm_providers(
    current_user: dict = Depends(get_current_user),
):
    """List all configured LLM providers with status."""
    llm = get_llm_service()
    statuses = await llm.get_all_provider_status()
    return JSONResponse(
        status_code=200,
        content={**await llm.get_active_provider(), "providers": statuses},
    )


@router.post("/providers/{provider_name}/test", response_model=DataResponse[LLMProviderTestData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="test_llm_provider",
    error_code_prefix="LLM_PROVIDERS",
)
async def test_llm_provider(
    provider_name: str,
    current_user: dict = Depends(get_current_user),
):
    """Test a specific LLM provider connection."""
    llm = get_llm_service()
    if provider_name not in llm.provider_routing:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown provider: {provider_name}",
        )
    is_healthy, error = await llm.is_provider_healthy(provider_name)
    return JSONResponse(
        status_code=200,
        content={"provider": provider_name, "available": is_healthy, "error": error},
    )


@router.get("/fallback-status")
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_fallback_status",
    error_code_prefix="LLM_PROVIDERS",
)
async def get_fallback_status(
    current_user: dict = Depends(get_current_user),
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Get LLM fallback chain status (GH#8998 - MVA-2999).

    Returns:
        - configured_chains: List of configured fallback chains
        - active_fallbacks: List of currently active fallback events
    """
    # Get configured fallback chains
    fallback_manager = get_fallback_chain_manager()
    chains_dict = fallback_manager.list_chains()

    configured_chains = [
        {
            "primary_model": primary,
            "fallback_chain": " → ".join(fallbacks),
            "provider": "multi",  # Can be multi-provider
        }
        for primary, fallbacks in chains_dict.items()
    ]

    # Get active fallbacks from Redis
    active_fallbacks: List[Dict[str, Any]] = []
    try:
        redis_client = get_redis_client(database="main")
        # Collect all matching keys across all scan pages (#10808: avoid N+1)
        all_keys: List = []
        scan_cursor = 0
        while True:
            scan_cursor, keys = redis_client.scan(
                scan_cursor,
                match="llm:fallback:active:*",
                count=100,
            )
            all_keys.extend(keys)
            if scan_cursor == 0:
                break

        # Batch-fetch all values in one pipeline (eliminates per-key round-trip)
        if all_keys:
            pipe = redis_client.pipeline()
            for key in all_keys:
                pipe.get(key)
            raw_values = pipe.execute()
            for key, data in zip(all_keys, raw_values):
                try:
                    if data:
                        active_fallbacks.append(json.loads(data))
                except Exception as exc:
                    logger.warning(
                        "Failed to parse fallback event from key %s: %s",
                        key,
                        exc,
                    )

    except Exception as exc:
        logger.warning(
            "Failed to fetch active fallbacks from Redis: %s",
            exc,
            exc_info=True,
        )

    return JSONResponse(
        status_code=200,
        content={
            "configured_chains": configured_chains,
            "active_fallbacks": active_fallbacks,
        },
    )
