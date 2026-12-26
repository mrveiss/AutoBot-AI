# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The 202 answer of an audio route that leaves a recording to the background run (#23731)."""

from typing import Literal

from pydantic import BaseModel


class TranscriptionQueuedResponse(BaseModel):
    """The recording that will hold the transcript."""

    recording_id: int
    status: Literal["queued"] = "queued"


QUEUED_RESPONSES = {202: {"model": TranscriptionQueuedResponse, "description": "A long recording, run in background"}}
