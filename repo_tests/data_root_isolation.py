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

import asyncio
import functools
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
    # TEMP_DIR is derived from DATA_DIR at class definition, so it does not follow (#22829).
    monkeypatch.setattr(PathConstants, "TEMP_DIR", Path(root) / "temp", raising=False)
    monkeypatch.setitem(vars(PATH), "TEMP_DIR", Path(root) / "temp")


def _skills_manager():
    """The ``skills.db`` engine manager, or None while the module has not been imported."""
    return getattr(sys.modules.get("skills.db"), "_manager", None)


def _reset_skills_engine(monkeypatch):
    """``skills.db`` caches its engine at module level; a test must not inherit the first test's data root."""
    manager = _skills_manager()
    if manager is not None:
        monkeypatch.setattr(manager, "_engine", None)
        monkeypatch.setattr(manager, "_session_factory", None)


def _dispose_skills_engine() -> None:
    """Close the pooled connections of the engine a test created, from an awaitable context.

    A synchronous ``dispose()`` outside a greenlet cannot await the aiosqlite driver close, so the connection's
    worker thread would survive. A private loop (not ``asyncio.run``) leaves the current event loop policy alone.
    Reads the manager afresh: a test that first imported ``skills.db`` was not patched at setup, and its engine
    must not outlive it either.
    """
    manager = _skills_manager()
    engine = getattr(manager, "_engine", None)
    if engine is None:
        return
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(engine.dispose())
    finally:
        loop.close()
    manager._engine = None
    manager._session_factory = None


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
    _reset_skills_engine(monkeypatch)
    yield
    _dispose_skills_engine()  # before monkeypatch restores the original engine


# Session-wide redirect (#22259). The per-test fixture above cannot reach a write made OUTSIDE a test function:
# at import/collection (a module-level ``get_workflow_scheduler()``) or in a session/module fixture. The cause is
# a pre-built in-process SSOT singleton (``get_config()``, cached) holding the repo default ``data``: a writer
# outside a test function (``auth_middleware._jwt_key_file``) resolves through it. ``pytest_configure`` runs
# before collection and in every xdist worker. A child process a test spawns inherits only ``AUTOBOT_DATA_DIR``
# (the SSOT alias), NOT ``REDIRECT`` (in-process, so no production-read env var can relocate it): a child writer
# going through ``runtime_data_dir`` resolves the cwd-relative ``data/``, which is why the guard
# (``autobot-backend/testkit/data_tree_isolation.py``, ``_DATA_TREES``) watches ``autobot-backend/data`` and
# the repo ``data/``. The session ``REDIRECT`` is ``root/data`` while the SSOT ``data_dir`` is ``root``: the
# ``runtime_data_dir`` writers append their own ``data`` subdirectory to the redirect, the SSOT ones do not.
_SESSION_STATE: dict = {}
_ENV = "AUTOBOT_DATA_DIR"
_ABSENT = object()


def _built_singleton():
    """The ``get_config()`` instance if one is already built, else None; never builds it.

    Building at configure time would freeze an instance a test module that sets env at import expects to be built
    later. A lazily built config reads ``AUTOBOT_DATA_DIR``, set before collection, so nothing needs mutating then.
    """
    from autobot_shared.ssot_config import get_config

    return get_config() if get_config.cache_info().currsize else None


def _redirect_ssot_session(root: Path) -> None:
    """Move the IN-PROCESS SSOT data root for the whole session.

    Only an already-built singleton is mutated (see ``_built_singleton``). ``PathConstants`` / ``PATH`` are
    always set: importing ``ssot_constants`` only imports ``ssot_config`` (no ``get_config()`` call at import), and
    their import-frozen ``DATA_DIR`` would otherwise be the repo default for a later importer. The per-test fixture
    restores to these values, not to the repo default.
    """
    from autobot_shared.ssot_constants import PATH, PathConstants

    built = _built_singleton()
    old_dir = built.path.data_dir if built is not None else _ABSENT
    _SESSION_STATE["ssot"] = (old_dir, PathConstants.DATA_DIR, vars(PATH).get("DATA_DIR", _ABSENT))
    _SESSION_STATE["ssot_temp"] = (PathConstants.TEMP_DIR, vars(PATH).get("TEMP_DIR", _ABSENT))
    if built is not None:
        built.path.data_dir = str(root)
    PathConstants.DATA_DIR = root
    vars(PATH)["DATA_DIR"] = root
    PathConstants.TEMP_DIR = root / "temp"  # derived from DATA_DIR at class definition (#22829)
    vars(PATH)["TEMP_DIR"] = root / "temp"


def _restore_ssot_session() -> None:
    saved = _SESSION_STATE.pop("ssot", None)
    if saved is None:
        return
    from autobot_shared.ssot_constants import PATH, PathConstants

    built = _built_singleton()
    if built is not None and saved[0] is not _ABSENT:
        built.path.data_dir = saved[0]
    elif built is not None:
        from autobot_shared.ssot_config import get_config

        get_config.cache_clear()  # built during the session, so it holds the session dir deleted at unconfigure
    PathConstants.DATA_DIR = saved[1]
    if saved[2] is _ABSENT:
        vars(PATH).pop("DATA_DIR", None)
    else:
        vars(PATH)["DATA_DIR"] = saved[2]
    _restore_temp_dir(PATH, PathConstants, _SESSION_STATE.pop("ssot_temp", None))


def _restore_temp_dir(path, constants, saved) -> None:  # noqa: ANN001
    """Put back the ``TEMP_DIR`` the session redirect replaced (#22829)."""
    if saved is None:
        return
    constants.TEMP_DIR = saved[0]
    if saved[1] is _ABSENT:
        vars(path).pop("TEMP_DIR", None)
    else:
        vars(path)["TEMP_DIR"] = saved[1]


def _pin_rebuilt_config(root: Path) -> None:
    """Make an ``AutoBotConfig`` built later with ``AUTOBOT_DATA_DIR`` absent from the environment keep ``root``.

    A test that runs under ``patch.dict(os.environ, {}, clear=True)`` or clears ``get_config``'s cache lets the next
    lazily built config read the repo default ``data`` (``auth_middleware._jwt_key_file`` then writes the JWT key
    under ``<repo>/data``). A build that sees the variable already honours it, so only the absent case is pinned.
    """
    from autobot_shared.ssot_config import AutoBotConfig

    if "ctor" in _SESSION_STATE:
        return
    original = AutoBotConfig.__init__
    _SESSION_STATE["ctor"] = (original, "__init__" in vars(AutoBotConfig))

    @functools.wraps(original)
    def _init(self, *args, **kwargs):
        original(self, *args, **kwargs)
        if _ENV not in os.environ:
            self.path.data_dir = str(root)

    AutoBotConfig.__init__ = _init


def _unpin_rebuilt_config() -> None:
    saved = _SESSION_STATE.pop("ctor", None)
    if saved is not None:
        from autobot_shared.ssot_config import AutoBotConfig

        original, was_own = saved
        if was_own:
            AutoBotConfig.__init__ = original
        else:
            delattr(AutoBotConfig, "__init__")


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config) -> None:
    """Point the data root of collection-time, session-scoped and child-process writers at a session tmp dir.

    ``tryfirst``: ``autobot-backend/conftest.py::pytest_configure`` real-loads every ``services/*.py`` module, and
    ``services/causal_inference_engine.py`` imports ``context_aware_decision``, whose ``__init__`` builds a
    ``MemoryManager()`` at import. Hooks run last-registered first, so without this that manager resolved
    ``runtime_data_dir`` while ``REDIRECT`` was still ``None`` and held the cwd-relative ``data/unified_memory.db``
    for the whole session (#22259).
    """
    from autobot_shared import runtime_data_paths

    root = Path(tempfile.mkdtemp(prefix="autobot-session-data-"))
    (root / "data").mkdir(parents=True, exist_ok=True)
    _SESSION_STATE.update(root=root, env=os.environ.get(_ENV), redirect=runtime_data_paths.REDIRECT)
    os.environ[_ENV] = str(root)
    runtime_data_paths.REDIRECT = root / "data"
    if _SSOT_AVAILABLE:
        _redirect_ssot_session(root)
        _pin_rebuilt_config(root)


def pytest_unconfigure(config) -> None:
    """Restore the environment and the redirect, and remove the session tmp dir."""
    from autobot_shared import runtime_data_paths

    if "root" not in _SESSION_STATE:
        return
    _unpin_rebuilt_config()
    _restore_ssot_session()
    old = _SESSION_STATE.pop("env")
    if old is None:
        os.environ.pop(_ENV, None)
    else:
        os.environ[_ENV] = old
    runtime_data_paths.REDIRECT = _SESSION_STATE.pop("redirect")
    shutil.rmtree(_SESSION_STATE.pop("root"), ignore_errors=True)
