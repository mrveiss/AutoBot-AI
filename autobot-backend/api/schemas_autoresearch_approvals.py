# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Request and response models of ``api/autoresearch_approvals.py`` (#13421)."""

from typing import Any, Dict, List

from pydantic import BaseModel, Field


class ApprovalDecisionRequest(BaseModel):
    decision: str = Field(..., pattern=r"^(approved|rejected)\z")


class ApprovalRequestList(BaseModel):
    approvals: List[Dict[str, Any]]


class ApprovalDecisionRecorded(BaseModel):
    session_id: str
    experiment_id: str
    decision: str
