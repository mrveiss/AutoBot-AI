# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one loader of the REAL ``vault_client.py`` for tests (#20750, #23533).

The conftest stubs ``user_management`` session-wide, so a test that needs the genuine module loads it from its file.
"""

import importlib.util
from pathlib import Path
from types import ModuleType

_VAULT_CLIENT = Path(__file__).resolve().parents[1] / "user_management" / "services" / "vault_client.py"


def load_vault_client() -> ModuleType:
    """A fresh copy of ``vault_client`` executed from its file."""
    spec = importlib.util.spec_from_file_location("_vault_client_20750", _VAULT_CLIENT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
