# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Environment for a test's child interpreter that must not write into the repo ``data/`` tree (#22259).

A child that imports application modules builds import-time singletons whose production default is the
cwd-relative ``data/``. It cannot see the parent's in-process redirect, so it runs with ``cwd=<scratch dir>``
and ``AUTOBOT_DATA_DIR`` under that dir. Because the cwd changes, every ``PYTHONPATH`` entry is made absolute
against the PARENT's cwd here, before the child starts (a relative ``""`` or ``"."`` would otherwise resolve
to the scratch dir and break imports).
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from pathlib import Path

DATA_DIR_ENV = "AUTOBOT_DATA_DIR"


def absolute_pythonpath(entries: Iterable[str | Path]) -> str:
    """``entries`` joined as a PYTHONPATH, each resolved from the current cwd (empty entries mean cwd)."""
    return os.pathsep.join(str(Path(str(p) or ".").resolve()) for p in entries)


def isolated_child_env(
    scratch: Path, pythonpath: Iterable[str | Path], base: Mapping[str, str] | None = None
) -> dict[str, str]:
    """``base`` (default ``os.environ``) with an absolute PYTHONPATH and the data root under ``scratch``.

    Run the child with ``cwd=scratch``.
    """
    env = dict(os.environ if base is None else base)
    env["PYTHONPATH"] = absolute_pythonpath(pythonpath)
    env[DATA_DIR_ENV] = str(scratch_data_dir(scratch))
    return env


def scratch_data_dir(scratch: Path) -> Path:
    """The one rule for where a scratch child's data root lives."""
    return scratch / "data"


def redirect_child_data_roots(data_dir: Path) -> None:
    """Point the in-process data roots of THIS interpreter at ``data_dir`` (the child-side half of the rule).

    ``AUTOBOT_DATA_DIR`` (see :func:`isolated_child_env`) moves every writer that resolves through the SSOT
    config. Two kinds of writer ignore it: ``runtime_data_dir`` writers (conversation files, operation
    checkpoints, system knowledge, the skills database) keep their production default unless ``REDIRECT`` is set
    in-process, and ``PATH.DATA_DIR`` / ``get_data_path`` (the security stores) are frozen at import to
    ``<repo>/data``. Call this before the application modules are imported (#22829).
    """
    from autobot_shared import runtime_data_paths
    from autobot_shared.ssot_constants import PATH, PathConstants

    runtime_data_paths.REDIRECT = data_dir
    PathConstants.DATA_DIR = data_dir  # classmethods (``get_data_path``)
    vars(PATH)["DATA_DIR"] = data_dir  # the frozen instance holds its own copy of the default
    PathConstants.TEMP_DIR = data_dir / "temp"  # derived from DATA_DIR at class definition, so it does not follow
    vars(PATH)["TEMP_DIR"] = data_dir / "temp"
