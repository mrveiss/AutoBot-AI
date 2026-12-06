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
import sys
import tempfile
from pathlib import Path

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


def _reset_skills_engine(monkeypatch):
    """``skills.db`` caches its engine at module level; a test must not inherit the first test's data root.

    Returns the manager (or None) so the fixture can dispose the engine the test created.
    """
    skills_db = sys.modules.get("skills.db")
    manager = getattr(skills_db, "_manager", None)
    if manager is not None:
        monkeypatch.setattr(manager, "_engine", None)
        monkeypatch.setattr(manager, "_session_factory", None)
    return manager


def _dispose_skills_engine(manager) -> None:
    """Dispose the engine a test created (sync: the async ``close`` cannot run from a finalizer)."""
    engine = getattr(manager, "_engine", None)
    if engine is not None:
        engine.sync_engine.dispose()
        manager._engine = None


@pytest.fixture(autouse=True)
def isolate_data_root(monkeypatch, tmp_path_factory):
    """Point the one data root, and the runtime-data redirect, at a per-test dir that is NOT inside ``tmp_path``.

    A sibling of ``tmp_path`` (not a child): tests list ``tmp_path`` (``iterdir``, ``ls``, a walker) and must see
    only what they wrote.
    """
    from autobot_shared import runtime_data_paths

    root = tmp_path_factory.mktemp("data")  # exists already: SQLite does not create parent directories
    monkeypatch.setattr(runtime_data_paths, "REDIRECT", root)
    if _SSOT_AVAILABLE:
        _redirect_ssot(monkeypatch, root)
    manager = _reset_skills_engine(monkeypatch)
    yield
    if manager is not None:
        _dispose_skills_engine(manager)  # before monkeypatch restores the original engine


# Session-wide redirect (#22259). The per-test fixture above cannot reach a write made OUTSIDE a test function:
# at import/collection (a module-level ``get_workflow_scheduler()``), in a session/module fixture, or in a child
# process a test spawns (``repo_tests/cross_service_permission_parity_18263_test.py`` runs the backend with
# ``cwd=autobot-backend`` and the inherited env: its ``get_auth_middleware()`` wrote ``data/service-keys``).
# ``pytest_configure`` runs before collection and in every xdist worker. ``AUTOBOT_DATA_DIR`` (the SSOT alias) is
# inherited by children; ``REDIRECT`` is set in-process only, so no production-read env var can relocate it.
_SESSION_STATE: dict = {}
_ENV = "AUTOBOT_DATA_DIR"


def _redirect_ssot_session(root: Path) -> None:
    """Move the IN-PROCESS SSOT data root for the whole session.

    The env var only reaches a config built after it is set. ``get_config()`` is a cached singleton that an
    earlier plugin or conftest may already have built with the default ``data`` (the repo tree); a writer that runs
    outside a test function (collection, a session/module fixture, an app built at import: the JWT key file written
    by ``auth_middleware._jwt_key_file``) would keep resolving it there. The per-test fixture restores to these
    values, not to the repo default.
    """
    from autobot_shared.ssot_config import config as ssot
    from autobot_shared.ssot_constants import PATH, PathConstants

    _SESSION_STATE["ssot"] = (ssot.path.data_dir, PathConstants.DATA_DIR, vars(PATH).get("DATA_DIR"))
    ssot.path.data_dir = str(root)
    PathConstants.DATA_DIR = root
    vars(PATH)["DATA_DIR"] = root


def _restore_ssot_session() -> None:
    saved = _SESSION_STATE.pop("ssot", None)
    if saved is None:
        return
    from autobot_shared.ssot_config import config as ssot
    from autobot_shared.ssot_constants import PATH, PathConstants

    ssot.path.data_dir, PathConstants.DATA_DIR = saved[0], saved[1]
    vars(PATH)["DATA_DIR"] = saved[2]


def pytest_configure(config) -> None:
    """Point the data root of collection-time, session-scoped and child-process writers at a session tmp dir."""
    from autobot_shared import runtime_data_paths

    root = Path(tempfile.mkdtemp(prefix="autobot-session-data-"))
    (root / "data").mkdir(parents=True, exist_ok=True)
    _SESSION_STATE.update(root=root, env=os.environ.get(_ENV), redirect=runtime_data_paths.REDIRECT)
    os.environ[_ENV] = str(root)
    runtime_data_paths.REDIRECT = root / "data"
    if _SSOT_AVAILABLE:
        _redirect_ssot_session(root)


def pytest_unconfigure(config) -> None:
    """Restore the environment and the redirect, and remove the session tmp dir."""
    from autobot_shared import runtime_data_paths

    if "root" not in _SESSION_STATE:
        return
    _restore_ssot_session()
    old = _SESSION_STATE.pop("env")
    if old is None:
        os.environ.pop(_ENV, None)
    else:
        os.environ[_ENV] = old
    runtime_data_paths.REDIRECT = _SESSION_STATE.pop("redirect")
    shutil.rmtree(_SESSION_STATE.pop("root"), ignore_errors=True)
