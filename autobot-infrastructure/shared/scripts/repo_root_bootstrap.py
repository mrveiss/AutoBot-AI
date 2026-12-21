# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one repo-root ``sys.path`` bootstrap for the standalone infrastructure scripts (#22566).

``autobot_shared`` lives at the repository root, which is not on ``sys.path`` when a script in
this directory is run standalone. ``autobot_shared`` cannot supply this itself because it is the
thing being made importable, so the helper sits beside the scripts: a script's own directory is
``sys.path[0]``, so ``import repo_root_bootstrap`` resolves before any ``autobot_shared`` import.

Importing this module puts the repo root on ``sys.path`` (idempotent). A script writes::

    import repo_root_bootstrap  # noqa: F401 - puts the repo root on sys.path

    from autobot_shared.script_output import print_step  # noqa: E402

``repo_tests/repo_root_bootstrap_22566_test`` fails if a script here re-adds its own copy.
"""

import sys
from pathlib import Path

# Found by marker, not by counting directory levels, so moving this file cannot silently point
# the bootstrap at the wrong directory.
_MARKER = Path("autobot_shared") / "__init__.py"
_found = next((p for p in Path(__file__).resolve().parents if (p / _MARKER).is_file()), None)
if _found is None:
    raise RuntimeError(f"{__file__}: no parent directory holds {_MARKER}; cannot locate the repo root")
REPO_ROOT = _found

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def add_backend_to_path(*, ahead_of_root: bool = False) -> None:
    """Also put ``autobot-backend`` on ``sys.path``, for scripts that import backend modules.

    It lands right behind the repo root by default (where the old
    ``for p in (backend, root): sys.path.insert(0, p)`` loop left it); ``ahead_of_root=True`` puts it
    right before the root (the ``(root, backend)`` loop order). Placement is relative to wherever the
    root actually sits on ``sys.path``, so a root that came in earlier via PYTHONPATH is respected.
    """
    backend = str(REPO_ROOT / "autobot-backend")
    if backend in sys.path:
        return
    root_at = sys.path.index(str(REPO_ROOT))
    sys.path.insert(root_at if ahead_of_root else root_at + 1, backend)
