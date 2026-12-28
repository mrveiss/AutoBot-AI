# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Import-path bootstrap shared by every standalone script in ``auto-tools/`` (#19913).

``auto-tools/`` has no ``__init__.py`` (a hyphenated directory is not a package
identifier), so each script is run as ``python <script>.py`` and Python puts only
this directory on ``sys.path``. The scripts import ``utils.*`` (``autobot-backend``)
and ``autobot_shared.*`` (the repository root), which only resolved when the caller
had already set ``PYTHONPATH``.

Importing this module first, from a script's first import line, puts all three roots
on ``sys.path`` -- the #18288 backend-tool pattern (the backend plus the repository
root, derived from this file's location, never hardcoded). It is the one home: a
script never carries its own ``sys.path`` patch. Importing it is idempotent.
"""

import sys
from pathlib import Path

AUTO_TOOLS_DIR = Path(__file__).resolve().parent
BACKEND_ROOT = AUTO_TOOLS_DIR.parents[1]
REPO_ROOT = BACKEND_ROOT.parent


def ensure_import_paths() -> None:
    """Put the repository root, the backend and this directory on ``sys.path`` (once each)."""
    for root in (REPO_ROOT, BACKEND_ROOT, AUTO_TOOLS_DIR):
        entry = str(root)
        if entry not in sys.path:
            sys.path.insert(0, entry)


ensure_import_paths()
