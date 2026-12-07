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
    env["AUTOBOT_DATA_DIR"] = str(scratch / "data")
    return env
