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

import importlib.util
import os
import shutil
import tempfile

import pytest

# ``autobot_shared.ssot_config`` imports pydantic. The ``short-check`` job (``.github/workflows/ci.yml``) runs the
# fast guards in an interpreter with only pytest/pyyaml/jinja2, where no test can import the SSOT config and so
# none can reach a writer that resolves its root through it. Only ``runtime_data_paths`` (stdlib-only) applies there.
_SSOT_AVAILABLE = importlib.util.find_spec("pydantic") is not None


def _redirect_ssot(monkeypatch, root) -> None:
    """Point the SSOT data root (config object plus the frozen constants) at ``root``."""
    from autobot_shared.ssot_config import config as ssot
    from autobot_shared.ssot_constants import PATH, PathConstants

    # ``raising=False`` keeps a test that stubbed the SSOT config with a spec'd mock working.
    monkeypatch.setattr(ssot.path, "data_dir", str(root), raising=False)
    monkeypatch.setattr(PathConstants, "DATA_DIR", root, raising=False)  # classmethods (``get_data_path``)
    monkeypatch.setitem(vars(PATH), "DATA_DIR", root)  # the frozen instance holds its own copy of the default


@pytest.fixture(autouse=True)
def isolate_data_root(monkeypatch, tmp_path):
    """Point the one data root, and the runtime-data redirect, at ``tmp_path/data``."""
    from autobot_shared import runtime_data_paths

    root = tmp_path / "data"
    monkeypatch.setattr(runtime_data_paths, "REDIRECT", root)
    if _SSOT_AVAILABLE:
        _redirect_ssot(monkeypatch, root)


# Session-wide redirect (#22259). The per-test fixture above cannot reach a write made OUTSIDE a test function:
# at import/collection (a module-level ``get_workflow_scheduler()``), in a session/module fixture, or in a child
# process a test spawns (``repo_tests/cross_service_permission_parity_18263_test.py`` runs the backend with
# ``cwd=autobot-backend`` and the inherited env: its ``get_auth_middleware()`` wrote ``data/service-keys``).
# ``pytest_configure`` runs before collection and in every xdist worker; the env vars are inherited by children.
_SESSION_ENV = ("AUTOBOT_DATA_DIR", "AUTOBOT_RUNTIME_DATA_REDIRECT")
_SESSION_STATE: dict = {}


def pytest_configure(config) -> None:
    """Point the data root of collection-time, session-scoped and child-process writers at a session tmp dir."""
    root = tempfile.mkdtemp(prefix="autobot-session-data-")
    _SESSION_STATE["root"] = root
    _SESSION_STATE["env"] = {name: os.environ.get(name) for name in _SESSION_ENV}
    for name in _SESSION_ENV:
        os.environ[name] = root


def pytest_unconfigure(config) -> None:
    """Restore the environment and remove the session tmp dir."""
    for name, old in _SESSION_STATE.pop("env", {}).items():
        if old is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = old
    root = _SESSION_STATE.pop("root", None)
    if root:
        shutil.rmtree(root, ignore_errors=True)
