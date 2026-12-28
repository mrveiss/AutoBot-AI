# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Load a script that lives under ``autobot-infrastructure/shared/scripts`` by path (#18291).

That directory is not a package, so the backend reaches a script there by file location, resolved
through :func:`autobot_shared.paths.infrastructure_dir` (code_source's copy in an install, the checkout
otherwise) instead of guessing a ``parent`` count or a ``sys.path`` entry.
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

from autobot_shared.paths import infrastructure_dir

_SCRIPTS_SUBDIR = ("shared", "scripts")


def load_infra_script(filename: str, fallback_root: Path | None = None) -> ModuleType:
    """Import ``autobot-infrastructure/shared/scripts/<filename>`` and return the module.

    Raises ``ImportError`` when the file is absent or cannot be loaded, so callers keep their
    existing ``except ImportError`` handling.
    """
    path = infrastructure_dir(fallback_root=fallback_root).joinpath(*_SCRIPTS_SUBDIR, filename)
    name = f"infra_script_{path.stem}"
    if name in sys.modules:
        cached = sys.modules[name]
        if cached is None:
            raise ImportError(f"infrastructure script failed to load once and is not run again: {path}")
        return cached
    spec = importlib.util.spec_from_file_location(name, path) if path.is_file() else None
    if spec is None or spec.loader is None:
        raise ImportError(f"infrastructure script not found: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules[name] = None  # the first failure is final: a retry raises ImportError and never re-runs the file
        raise
    return module
