# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Request and response models of the speech setup routes (``api/speech_setup.py``, #24187)."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel


class SpeechProviderState(BaseModel):
    id: str
    name: str
    #: Its key is stored; the key itself never leaves the vault.
    configured: bool
    languages: list[str]


class SpeechSetup(BaseModel):
    #: None: not configured. "local": on AutoBot's own servers. Else the external provider's id.
    choice: Optional[str]
    providers: list[SpeechProviderState]
    #: The administrator allowed the browser's own recogniser (#24219).
    browser_recogniser_allowed: bool = False


class SpeechSetupStatus(BaseModel):
    configured: bool
    #: True while audio is sent to a company outside AutoBot.
    external: bool
    #: False: no browser may use its own recogniser, whatever its user chose (#24219).
    browser_recogniser_allowed: bool = False


class SpeechChoice(BaseModel):
    choice: Optional[str] = None
    #: None: leave it as it is.
    browser_recogniser_allowed: Optional[bool] = None
