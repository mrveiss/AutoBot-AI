# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Refuse a pytest run that would collect both backends in one session (#13358).

Both backends ship top-level packages with the same names (``api``, ``middleware``, ``services`` and more, see
the note in ``pytest.ini``), so one session imports the wrong one and fails with an ``ImportError``. The root
``conftest.py`` calls this before either backend's conftest loads.
"""

from pathlib import Path

import pytest

BACKEND_TREES = ("autobot-backend", "autobot-slm-backend")


def collected_backend_trees(args: list[str], cwd: Path, root: Path, ignored: list[str]) -> list[str]:
    """The backend trees of *root* that collecting *args* from *cwd* reaches."""
    targets = [(cwd / arg.split("::")[0]).resolve() for arg in args]
    skipped = [(cwd / path).resolve() for path in ignored]
    reached = []
    for name in BACKEND_TREES:
        tree = (root / name).resolve()
        inside = any(target == tree or tree in target.parents for target in targets)
        above = any(target in tree.parents for target in targets)
        if inside or (above and not any(path == tree or path in tree.parents for path in skipped)):
            reached.append(name)
    return reached


def refuse_both_backends(config: pytest.Config) -> None:
    """Raise a usage error when this run's paths reach both backends."""
    options = config.known_args_namespace
    cwd, root = config.invocation_params.dir, config.rootpath
    # With no path argument pytest collects ``testpaths`` at the root, and the current directory elsewhere.
    args = options.file_or_dir or (config.getini("testpaths") if cwd == root else [str(cwd)])
    if len(collected_backend_trees(args, cwd, root, options.ignore or [])) < len(BACKEND_TREES):
        return
    backend, slm = BACKEND_TREES
    raise pytest.UsageError(
        f"{backend}/ and {slm}/ cannot be collected in one pytest run: both ship top-level packages with the "
        f"same names (api, middleware, services). Run them apart: `pytest {backend}` and then `pytest {slm}`."
    )
