# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Connection-test bodies for the CI/CD and cloud integration routes (#22637).

Neither body carries a credential: ``X-Credential-Ref`` names the vault secret, and a body that
still sends one is refused (``extra="forbid"``).
"""

from typing import Any, Dict

from pydantic import BaseModel, ConfigDict, Field

from api.schemas_workflows import CICDProvider


class CICDConnectionTestBody(BaseModel):
    """CI/CD connection test: provider and URL only."""

    model_config = ConfigDict(extra="forbid")

    provider: CICDProvider = Field(..., description="CI/CD provider type")
    base_url: str = Field(..., description="Base URL of the CI/CD service")


class CloudConnectionTestBody(BaseModel):
    """Cloud connection test: provider and config only."""

    model_config = ConfigDict(extra="forbid")

    provider: str = Field(..., description="Cloud provider (aws, azure, gcp)")
    extra: Dict[str, Any] = Field(default_factory=dict, description="Provider-specific config")
