# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Request and response of the speech terms routes (#20099)."""

from pydantic import BaseModel


class SpeechTermsUpdate(BaseModel):
    """The whole list as it is to be stored."""

    terms: list[str]


class SpeechTermsResponse(BaseModel):
    """The stored list and its limits."""

    terms: list[str]
    max_terms: int
    max_chars: int
