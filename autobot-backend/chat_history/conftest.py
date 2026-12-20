# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""chat_history tests never reach the network: the summariser's thinking-capability lookup is stubbed (#23532)."""

from unittest.mock import AsyncMock, patch

import pytest


@pytest.fixture(autouse=True)
def no_capability_lookup():
    """Every model is a non-thinking one unless a test patches ``resolve_model_supports_thinking`` itself."""
    with patch("chat_workflow.reasoning_kwargs.resolve_model_supports_thinking", AsyncMock(return_value=False)):
        yield
