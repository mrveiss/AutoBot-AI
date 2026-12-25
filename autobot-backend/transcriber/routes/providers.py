# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Transcriber provider selection routes (Issue #10147).

GET  /api/transcriber/providers  — list configured cloud providers + active selection
PATCH /api/transcriber/providers — set the active provider (saved; the backend and the worker share it)

Privacy note: never returns API keys or credentials.
"""

import asyncio
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth_middleware import check_admin_permission
from autobot_shared.error_boundaries import PassThroughError
from autobot_shared.logging_manager import get_logger
from transcriber.deps import authenticate
from voice_processing.providers.selection import (
    get_active_asr_provider_id,
    list_available_providers,
    set_active_asr_provider,
)

logger = get_logger(__name__)

router = APIRouter(tags=["transcriber-providers"], dependencies=[Depends(authenticate)])


class TranscriberProviderInfo(BaseModel):
    id: str
    name: str
    configured: bool
    languages: List[str]


class TranscriberProvidersResponse(BaseModel):
    selected: Optional[str]
    providers: List[TranscriberProviderInfo]


class SetProviderRequest(BaseModel):
    provider: Optional[str]


@router.get("/providers", response_model=TranscriberProvidersResponse)
async def list_providers() -> Dict[str, Any]:
    """List all cloud ASR providers and the currently active selection.

    Only shows metadata (id, name, configured, languages) — never returns keys.
    """
    providers = await asyncio.to_thread(list_available_providers)  # #23409: is_configured reads the vault
    return {
        "selected": await asyncio.to_thread(get_active_asr_provider_id),
        "providers": providers,
    }


@router.patch("/providers", dependencies=[Depends(check_admin_permission)])  # #16333: the one admin gate
async def set_provider(body: SetProviderRequest) -> Dict[str, Any]:
    """Set the active cloud ASR provider.

    Admin-only (owner ruling 2026-09-11): it decides which cloud provider receives every user's audio.

    The choice is saved in the settings the backend and the worker share; TRANSCRIBER_ASR_PROVIDER is only
    the default until one is saved.

    Pass {"provider": null} to choose no provider (local engines only).
    """
    try:
        await asyncio.to_thread(set_active_asr_provider, body.provider)
    except PassThroughError:
        raise  # a refused settings write is a ValueError too, and not a bad provider (#23738)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    logger.info("Cloud ASR provider updated to: %s", body.provider)
    providers = await asyncio.to_thread(list_available_providers)  # #23409: is_configured reads the vault
    return {
        "selected": await asyncio.to_thread(get_active_asr_provider_id),
        "providers": providers,
    }
