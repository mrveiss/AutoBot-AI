# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``deploy-native.sh`` names the NPU worker's own host, the one its inventory deploys the worker to (#24268)."""

from __future__ import annotations

import re

from repo_tests._paths import repo_root

_ANSIBLE = "autobot-slm-backend/ansible"


def _read(rel: str) -> str:
    return (repo_root() / _ANSIBLE / rel).read_text(encoding="utf-8")


def test_the_env_file_and_the_check_name_the_host_the_inventory_deploys_the_worker_to() -> None:
    assert "lookup('env', 'AUTOBOT_NPU_WORKER_HOST')" in _read("inventory/production.yml")
    script = _read("deploy-native.sh")
    assert re.findall(r"^AUTOBOT_NPU_WORKER_HOST=(.*)$", script, re.MULTILINE) == ["${AUTOBOT_NPU_WORKER_HOST}"]
    assert re.findall(r'"\$\{(\w+)\}:[^"|]*\|NPU Worker"', script) == ["AUTOBOT_NPU_WORKER_HOST"]
