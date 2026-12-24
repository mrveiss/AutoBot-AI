# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The LLM config synchronizer writes through ``config_manager``, not the SSOT proxy (#21570).

The proxy has no ``set_nested()``; the AttributeError was swallowed into a generic
``{"status": "error"}``, so the models list was never saved.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import config as config_pkg
import utils.llm_config_sync as sync_module
from utils.connection_utils import ModelManager


def test_populating_models_saves_through_the_config_manager():
    manager, saved = object(), []
    found = {"status": "success", "models": [{"name": "model-a"}, "model-b"]}
    with (
        # The module's own dict: it wins over the lazy lookup, and nothing is left behind afterwards.
        patch.dict(vars(config_pkg), {"config_manager": manager}),
        patch.object(ModelManager, "get_available_models", AsyncMock(return_value=found)),
        patch.object(sync_module, "set_nested_and_save", lambda *args: saved.append(args)),
    ):
        result = asyncio.run(sync_module.LLMConfigurationSynchronizer.ensure_models_populated())
    assert result["status"] == "success"
    assert saved == [(manager, "backend.llm.local.providers.ollama.models", ["model-a", "model-b"])]
