# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Load an ``autobot-backend/code_analysis/auto-tools`` script by path, test-order independent (#23191).

auto-tools has no ``__init__.py`` and every script's first import is ``_bootstrap``, which resolved for
a repo_tests guard only when another test had put auto-tools on ``sys.path`` earlier in the session.
Here ``_bootstrap`` is loaded by path into ``sys.modules`` for the duration of the load; afterwards
``sys.path`` and the ``_bootstrap`` entry are restored. Packages the script imports while loading
(``utils``, ``code_intelligence``, ``autobot_shared.*``) stay cached in ``sys.modules``, as any import does.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

from repo_tests._paths import repo_root

AUTO_TOOLS_DIR = repo_root() / "autobot-backend" / "code_analysis" / "auto-tools"


def _exec_by_path(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_auto_tool(stem: str, module_name: str) -> ModuleType:
    """Execute ``auto-tools/<stem>.py`` as *module_name* with its ``_bootstrap`` loaded by path."""
    saved_path, saved_bootstrap = list(sys.path), sys.modules.get("_bootstrap")
    try:
        sys.modules["_bootstrap"] = _exec_by_path("_bootstrap", AUTO_TOOLS_DIR / "_bootstrap.py")
        return _exec_by_path(module_name, AUTO_TOOLS_DIR / f"{stem}.py")
    finally:
        sys.path[:] = saved_path
        if saved_bootstrap is None:
            sys.modules.pop("_bootstrap", None)
        else:
            sys.modules["_bootstrap"] = saved_bootstrap
