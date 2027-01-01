# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Take back what loading a shipped plugin puts in ``sys.modules`` (#23844).

The loader registers the plugin's modules, stand-in ``plugins`` packages and the ``plugin_sdk`` aliases.
``unload_plugin`` removes none of them. Register the fixture body with
``pytest.fixture(plugin_modules_restored, autouse=True)``.
"""

from __future__ import annotations

import sys
from typing import Iterator

_LOADER_ROOTS = frozenset({"plugins", "plugin_sdk"})


def _loader_modules() -> dict:
    return {name: module for name, module in sys.modules.copy().items() if name.split(".")[0] in _LOADER_ROOTS}


def plugin_modules_restored() -> Iterator[None]:
    """Leave the loader's ``sys.modules`` entries as they were before the test."""
    before = _loader_modules()
    yield
    for name in _loader_modules().keys() - before.keys():
        del sys.modules[name]
    sys.modules.update(before)
