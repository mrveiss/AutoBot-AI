# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``autobot_shared.redis_management`` stand-in modules, moved out of ``conftest.py`` (#23531).

The real package tries to open sockets at import time; tests must not do that. Moved verbatim so every
catch-all stub is marked through :func:`testkit.module_stub_loaders.mark_catch_all` without growing conftest.
"""

from __future__ import annotations

import sys
import types
from unittest.mock import MagicMock

from testkit.module_stub_loaders import mark_catch_all

_REDIS_MANAGEMENT_STUBS = (
    "autobot_shared.redis_management",
    "autobot_shared.redis_management.types",
    "autobot_shared.redis_management.connection_manager",
    "autobot_shared.redis_management.cache_wrapper",
    "autobot_shared.redis_management.config",
    "autobot_shared.redis_management.statistics",
)


def _canonical_mapping() -> dict[str, int]:
    """The one name -> number table, from the module that owns it; empty where the real package cannot import."""
    try:
        from autobot_shared.redis_management.types import DATABASE_MAPPING
    except ImportError:  # bare env without the redis package: stubs only, and no table to copy
        return {}
    return DATABASE_MAPPING


def install_redis_management_stubs() -> None:
    """Install each stub not already in ``sys.modules``; a genuine package that imports leaves none to install."""
    mapping = _canonical_mapping()
    for name in _REDIS_MANAGEMENT_STUBS:
        if name in sys.modules:
            continue
        stub = types.ModuleType(name)
        stub.__path__ = []
        stub.__package__ = name.rpartition(".")[0]
        stub.DATABASE_MAPPING = mapping  # type: ignore[attr-defined]
        mark_catch_all(stub, lambda attr: MagicMock())
        sys.modules[name] = stub
