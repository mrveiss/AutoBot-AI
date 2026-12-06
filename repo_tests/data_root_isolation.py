# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Repo-wide pytest plugin: every test's data root is a ``tmp_path`` (#22259).

The session guard (``autobot-backend/testkit/data_tree_isolation.py``) watches the repo ``data/`` trees for the
WHOLE run, but an autouse fixture in ``autobot-backend/conftest.py`` only covers tests under ``autobot-backend/``.
A test under ``autobot_shared/``, ``repo_tests/``, ``autobot-slm-backend/``, ``tools/`` ... that built a
writer (the JWT key file, the A2A trust audit db, the memory manager db) therefore wrote into the repo. Declared
from the rootdir conftest so one fixture covers every collected root.

The data root is ``ssot.path.data_dir`` (``AUTOBOT_DATA_DIR``; ``data_path`` is derived from it per call) and
``PathConstants.DATA_DIR`` (an import-frozen second spelling). Writers whose production default is NOT the data
root go through ``autobot_shared.runtime_data_paths.runtime_data_dir``; ``REDIRECT`` is set here. Production
never sets any of it.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolate_data_root(monkeypatch, tmp_path):
    """Point the one data root, and the runtime-data redirect, at ``tmp_path/data``."""
    from autobot_shared import runtime_data_paths
    from autobot_shared.ssot_config import config as ssot
    from autobot_shared.ssot_constants import PATH, PathConstants

    root = tmp_path / "data"
    # ``raising=False`` keeps a test that stubbed the SSOT config with a spec'd mock working.
    monkeypatch.setattr(ssot.path, "data_dir", str(root), raising=False)
    monkeypatch.setattr(PathConstants, "DATA_DIR", root, raising=False)  # classmethods (``get_data_path``)
    monkeypatch.setitem(vars(PATH), "DATA_DIR", root)  # the frozen instance holds its own copy of the default
    monkeypatch.setattr(runtime_data_paths, "REDIRECT", root)
