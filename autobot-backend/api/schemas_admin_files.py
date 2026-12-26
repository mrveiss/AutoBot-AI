# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response model of the SLM admin file browser's roots (#22149)."""

from typing import List

from pydantic import BaseModel


class AdminFileRootsResponse(BaseModel):
    """Response for GET /files/roots (admin browse roots; the first is the start directory)."""

    roots: List[str]
