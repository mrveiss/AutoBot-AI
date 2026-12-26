#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Network Constants — Re-export shim (#1195)
==========================================

Canonical module lives in ``autobot_shared/network_constants.py``.
This shim re-exports every name so that the 74+ backend files
using ``from constants.network_constants import ...`` keep working
with zero import changes.

Names are forwarded on access (PEP 562), never copied here (#23610): reading a
value such as ``BACKEND_URL`` is a ConfigRegistry lookup, which dials Redis, so
a module-level copy made every import of this shim do both (#12773).

The file is loaded directly via importlib to avoid a circular import:
  constants.network_constants → autobot_shared.__init__
  → redis_client → autobot_shared.redis_management.config
  → constants.network_constants  (incomplete)
"""

import importlib.util
import os
import sys
from typing import TYPE_CHECKING

# ---------------------------------------------------------------------------
# Load the canonical module directly from the file, bypassing
# autobot_shared/__init__.py which triggers a circular import chain.
# ---------------------------------------------------------------------------
_MOD_NAME = "autobot_shared.network_constants"

if _MOD_NAME not in sys.modules:
    _here = os.path.dirname(os.path.abspath(__file__))
    _root = os.path.dirname(os.path.dirname(_here))

    # Try autobot_shared/ first (actual directory), then autobot_shared/
    for _candidate in ("autobot_shared", "autobot_shared"):
        _shared_file = os.path.join(_root, _candidate, "network_constants.py")
        if os.path.isfile(_shared_file):
            break

    _spec = importlib.util.spec_from_file_location(_MOD_NAME, _shared_file)
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules[_MOD_NAME] = _mod
    _spec.loader.exec_module(_mod)
else:
    _mod = sys.modules[_MOD_NAME]

# Names for static analysers / IDE auto-complete only; __getattr__ supplies them at runtime.
if TYPE_CHECKING:
    from autobot_shared.network_constants import (
        DatabaseConstants,
        NetworkConfig,
        NetworkConstants,
        ServiceURLs,
        get_network_config,
    )

    BACKEND_URL: str
    FRONTEND_URL: str
    REDIS_HOST: str
    REDIS_VM_IP: str
    MAIN_MACHINE_IP: str
    LOCALHOST_IP: str

__all__ = [
    "NetworkConstants",
    "ServiceURLs",
    "NetworkConfig",
    "DatabaseConstants",
    "get_network_config",
    "BACKEND_URL",
    "FRONTEND_URL",
    "REDIS_HOST",
    "REDIS_VM_IP",
    "MAIN_MACHINE_IP",
    "LOCALHOST_IP",
]


def __getattr__(name: str):
    """Forward *name*, private names included, to the canonical module on every access (#23610)."""
    if name.startswith("__"):
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(_mod, name)  # an unknown name, or an error while resolving one, is reported by the module itself


def __dir__():
    return sorted(set(globals()) | {n for n in dir(_mod) if not n.startswith("__")})
