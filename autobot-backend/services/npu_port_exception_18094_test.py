# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The two NPU image literals for ``NPU_WORKER_PORT`` are a recorded exception, held to the registry (#18094)."""

import re
from pathlib import Path

import pytest

from autobot_shared.env_registry import REGISTRY

_REPO = Path(__file__).resolve().parents[2]
_DOCKER = "autobot-infrastructure/autobot-npu-worker/docker"
_FILES = ("npu_inference_server.py", "npu_worker_main.py")


@pytest.mark.parametrize("name", _FILES)
def test_the_literal_is_recorded_and_equals_the_registry(name: str):
    record = (_REPO / "docs" / "developer" / "ARCHITECTURE_EXCEPTIONS.md").read_text(encoding="utf-8")
    assert f"`{_DOCKER}/{name}` (`NPU_WORKER_PORT`)" in record
    source = (_REPO / _DOCKER / name).read_text(encoding="utf-8")
    assert re.findall(r"^\s*(?:from|import)\s+autobot_shared\b", source, flags=re.MULTILINE) == []
    assert re.findall(r'os\.getenv\("NPU_WORKER_PORT", (\d+)\)', source) == [str(REGISTRY["NPU_WORKER_PORT"].default)]
