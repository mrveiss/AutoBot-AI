# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the env-file generator and validator share: the ``complete.yaml`` reader (#18964) and overlay names."""

from pathlib import Path

import yaml

COMPLETE_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "complete.yaml"

#: Native-run env files laid over the base one: the generator and the validator read this list (#19342).
NATIVE_OVERLAYS = frozenset({".env.localhost", ".env.native-vm", ".env.network", ".env.network-template"})


def load_config():
    """Load the complete.yaml configuration"""
    with open(COMPLETE_CONFIG_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)
