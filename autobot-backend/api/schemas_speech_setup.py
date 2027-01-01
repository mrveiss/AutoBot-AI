# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Request and response models of the speech setup routes (``api/speech_setup.py``, #24187)."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from voice_processing.speech_output_server import MAX_NAME_LENGTH, MAX_NAMES
from voice_processing.speech_server import MAX_ADDRESS_LENGTH, MAX_MODEL_ID_LENGTH


class SpeechProviderState(BaseModel):
    id: str
    name: str
    #: Its key is stored; the key itself never leaves the vault. The speech server: its address and model are saved.
    configured: bool
    languages: list[str]


class SpeechOutputProviderState(BaseModel):
    id: str
    #: True: the text to be spoken is sent to a company outside AutoBot.
    external: bool
    languages: list[str]
    #: False: what it needs is not on this server, so it cannot speak yet.
    installed: bool = True
    #: False: an administrator has not set up what it needs. The speech server: nothing of it is saved.
    configured: bool = True


class SpeechServerSettings(BaseModel):
    """The OpenAI-compatible speech server (#23314); both blank: none. Both are always named."""

    model_config = ConfigDict(extra="forbid")

    base_url: str = Field(max_length=MAX_ADDRESS_LENGTH)
    model_id: str = Field(max_length=MAX_MODEL_ID_LENGTH)


class SpeechOutputServerSettings(BaseModel):
    """The OpenAI-compatible speech server that speaks (#23066); all blank: none. All are always named."""

    model_config = ConfigDict(extra="forbid")

    base_url: str = Field(max_length=MAX_ADDRESS_LENGTH)
    model_id: str = Field(max_length=MAX_NAME_LENGTH)
    voices: list[str] = Field(max_length=MAX_NAMES)
    default_voice: str = Field(max_length=MAX_NAME_LENGTH)
    languages: list[str] = Field(max_length=MAX_NAMES)


class SpeechSetup(BaseModel):
    #: None: not configured. "local": on AutoBot's own servers. Else the external provider's id.
    choice: Optional[str]
    providers: list[SpeechProviderState]
    #: Who speaks (#23066). None: not configured. "local": the speech worker on AutoBot's own servers. Else
    #: a provider's id.
    output_choice: Optional[str] = None
    output_providers: list[SpeechOutputProviderState] = []


class SpeechSetupStatus(BaseModel):
    configured: bool
    #: True while audio is sent to a provider: a company outside AutoBot, or the speech server when ``server``.
    external: bool
    #: True while the speech server an administrator named is chosen; where it runs is not said (#23314).
    server: bool = False
    #: True while recognition here is chosen but its model is not downloaded (#24022).
    local_model_missing: bool = False


class SpeechChoice(BaseModel):
    choice: Optional[str] = None
