# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Request and response shapes of ``api/speech_models.py`` (#24022)."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class SpeechModelRequest(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    model_id: str = Field(min_length=1, max_length=200)


class SpeechModelOut(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    model_id: str
    language: str
    language_codes: list[str]
    license: str
    size_bytes: int
    state: Literal["not_installed", "downloading", "stopped", "failed", "installed"]
    done_bytes: int
    #: Why the last download failed: no_network, blocked_address, disk_full,
    #: checksum, not_writable, server, failed.
    error: str = ""


class SpeechModelList(BaseModel):
    supported: bool
    cache_writable: bool
    free_bytes: int
    models: list[SpeechModelOut]
