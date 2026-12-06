# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No test writes chat files into a repo ``data/`` tree (#22259).

``ChatHistoryBase`` reads ``data.chats_directory`` / ``data.chat_history_file`` from the config
manager, falling back to ``misc.chats_directory`` / ``misc.chat_history_file`` (SSOT), and finally to
the cwd-relative ``data/chats`` / ``data/chat_history.json``. CI runs pytest from the repo root, local runs
from ``autobot-backend/``, so the relative default lands in a different tree each time. Two pieces:

* ``isolate_chat_data_paths`` (autouse, per test) sets those config keys to absolute paths under
  ``tmp_path``, and the single data root (``ssot.path.data_dir``, ``PathConstants.DATA_DIR``) to ``tmp_path/data``
  so every writer deriving from it is isolated together (#22259). It patches the SOURCES (the SSOT ``misc``
  object and ``ConfigManager.get``) and imports
  them inside the fixture, so it does not depend on which store module a test imported first.
  Relative ``TerminalLogger`` data dirs (``data/chats``, no config key) resolve under ``tmp_path`` too.
* ``register_data_tree_guard`` (called from ``pytest_configure``, controller only) snapshots BOTH
  ``<repo>/data`` and ``autobot-backend/data`` (path, mtime, size) plus the full
  ``git status --porcelain`` entries (modified-tracked and untracked), and ``pytest_sessionfinish`` fails the
  session on any new OR rewritten file, any new or changed porcelain entry, a missing snapshot, or an
  unavailable git. ``.gitignore:78`` ``data/*`` is anchored to the repo root, so ``<repo>/data`` is hidden
  from git (the filesystem snapshot is the only proof there) while ``autobot-backend/data`` is not (the git
  snapshot covers it).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from autobot_shared.paths import scrubbed_git_env

_BACKEND_ROOT = Path(__file__).resolve().parent.parent
_REPO_ROOT = _BACKEND_ROOT.parent
_DATA_TREES = (_REPO_ROOT / "data", _BACKEND_ROOT / "data")
_GIT_TIMEOUT_S = 60
_SNAPSHOT_KEY = pytest.StashKey[dict]()


def pytest_output_paths(config) -> frozenset[Path]:
    """Files pytest itself was told to write (``--junitxml``): run output, not a test leak."""
    xmlpath = getattr(config.option, "xmlpath", None)
    if not xmlpath:
        return frozenset()
    return frozenset({(Path(config.invocation_params.dir) / xmlpath).resolve()})


def snapshot_data_trees(trees=_DATA_TREES, ignore=frozenset()) -> dict[str, tuple]:
    """``path -> ("d",)`` for directories and ``("f", mtime_ns, size)`` for files, roots included."""
    found: dict[str, tuple] = {}
    for tree in trees:
        if not tree.is_dir():
            continue
        for path in (tree, *tree.rglob("*")):
            if ignore and path.resolve() in ignore:
                continue
            try:
                st = path.lstat()
            except OSError:  # removed between listing and stat
                continue
            found[str(path)] = ("d",) if path.is_dir() else ("f", st.st_mtime_ns, st.st_size)
    return found


def git_status_entries(repo_root: Path = _REPO_ROOT, ignore=frozenset()) -> frozenset[str] | None:
    """Every line of ``git status --porcelain`` (tracked changes and ``??``); ``None`` if git cannot answer."""
    try:
        done = subprocess.run(  # nosec B603 B607 -- fixed argv, read-only git status
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=repo_root, capture_output=True, text=True, timeout=_GIT_TIMEOUT_S, check=False,
            env=scrubbed_git_env(),
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return frozenset(line for line in done.stdout.splitlines() if (repo_root / line[3:]).resolve() not in ignore)


def capture_state(trees=_DATA_TREES, repo_root: Path = _REPO_ROOT, ignore=frozenset()) -> dict:
    """Everything the session guard compares: the filesystem snapshot and the porcelain entries.

    ``ignore`` holds resolved paths pytest was told to write itself (see ``pytest_output_paths``).
    """
    return {"fs": snapshot_data_trees(trees, ignore), "git": git_status_entries(repo_root, ignore)}


def diff_states(before: dict, after: dict) -> list[str]:
    """Human-readable findings: new or changed paths, new or changed git porcelain entries, git unavailable."""
    findings = [f"new: {p}" for p in sorted(after["fs"].keys() - before["fs"].keys())]
    findings += [f"changed: {p}" for p in sorted(p for p in before["fs"].keys() & after["fs"].keys()
                                                 if before["fs"][p] != after["fs"][p])]  # fmt: skip
    if before["git"] is None or after["git"] is None:
        findings.append("git status unavailable: cannot prove the work tree stayed clean (AC3)")
    else:
        findings += [f"git status: {p}" for p in sorted(after["git"] - before["git"])]
    return findings


def _is_controller(config) -> bool:
    """True on the single process that owns the session (not an xdist worker)."""
    return not hasattr(config, "workerinput")


def _report(session, findings: list[str]) -> None:
    listing = "\n  ".join(findings[:20])
    sys.stderr.write(f"\ntests changed the repo (isolate the store to tmp_path):\n  {listing}\n")
    session.exitstatus = pytest.ExitCode.TESTS_FAILED


def register_data_tree_guard(config) -> None:
    """Snapshot now and register the finish check (controller only); call from ``pytest_configure``."""
    if _is_controller(config):
        config.stash[_SNAPSHOT_KEY] = capture_state(ignore=pytest_output_paths(config))
        config.pluginmanager.register(_DataTreeGuard(), "data-tree-guard")


class _DataTreeGuard:
    """Plugin holding the ``pytest_sessionfinish`` hook, so it is registered by call, not by import side effect."""

    def pytest_sessionfinish(self, session, exitstatus):
        before = session.config.stash.get(_SNAPSHOT_KEY, None)
        if before is None:
            _report(session, ["no start-of-session snapshot was taken: the data-tree guard did not run"])
            return
        findings = diff_states(before, capture_state(ignore=pytest_output_paths(session.config)))
        if findings:
            _report(session, findings)


def _overriding_get(original, overrides: dict):
    """``ConfigManager.get`` with the ``data`` section's chat paths replaced."""

    def get(self, key, default=None):
        value = original(self, key, default)
        if key == "data":
            return {**(value or {}), **overrides}
        return value

    return get


def _overriding_get_nested(original, overrides: dict):
    """``ConfigManager.get_nested`` (reads ``_config``, bypassing ``get``) with the ``data.*`` keys replaced."""

    def get_nested(self, path, default=None):
        section, _, key = path.partition(".")
        if section == "data" and key in overrides:
            return overrides[key]
        return original(self, path, default)

    return get_nested


def _isolate_terminal_logger(monkeypatch, root: Path) -> None:
    """Resolve a relative ``TerminalLogger`` data dir (callers pass ``"data/chats"``) under ``root``."""
    from autobot_logging.terminal_logger import TerminalLogger

    original = TerminalLogger.__init__

    def _init(self, redis_client=None, data_dir="data/chats"):
        path = Path(data_dir)
        original(self, redis_client, str(path if path.is_absolute() else root / path))

    monkeypatch.setattr(TerminalLogger, "__init__", _init)


def _isolate_data_root(monkeypatch, root: Path) -> None:
    """Point the ONE data root at ``root``: every writer deriving from it lands under ``tmp_path`` together.

    ``ssot.path.data_dir`` (``AUTOBOT_DATA_DIR``) feeds ``data_path`` and ``PathsManager``; ``PathConstants.DATA_DIR``
    is the second, import-frozen spelling of the same directory. ``raising=False`` keeps a test that stubbed the SSOT
    config with a spec'd mock working: a source that lacks the attribute is skipped, the real one is patched.
    """
    from autobot_shared import runtime_data_paths
    from autobot_shared.ssot_config import config as ssot
    from autobot_shared.ssot_constants import PATH, PathConstants

    monkeypatch.setattr(ssot.path, "data_dir", str(root), raising=False)
    monkeypatch.setattr(PathConstants, "DATA_DIR", root, raising=False)  # classmethods (``get_data_path``)
    monkeypatch.setitem(vars(PATH), "DATA_DIR", root)  # the frozen instance holds its own copy of the default
    # Writers whose production default is NOT the data root (cwd ``data/``, ``<backend>/data``) keep it and
    # route through this one redirect, so their production paths are untouched (#22259, consolidation #18308).
    monkeypatch.setattr(runtime_data_paths, "REDIRECT", root)


@pytest.fixture(autouse=True)
def isolate_chat_data_paths(monkeypatch, tmp_path):
    """Point the data root, chat history directory, file and data dir at absolute paths under ``tmp_path``."""
    from autobot_shared.ssot_config import config as ssot
    from config.manager import ConfigManager

    chats, history = str(tmp_path / "chats"), str(tmp_path / "data" / "chat_history.json")
    _isolate_data_root(monkeypatch, tmp_path / "data")
    monkeypatch.setattr(ssot.misc, "chats_directory", chats, raising=False)
    monkeypatch.setattr(ssot.misc, "chat_history_file", history, raising=False)
    overrides = {"chats_directory": chats, "chat_history_file": history}
    monkeypatch.setattr(ConfigManager, "get", _overriding_get(ConfigManager.get, overrides))
    monkeypatch.setattr(ConfigManager, "get_nested", _overriding_get_nested(ConfigManager.get_nested, overrides))
    _isolate_terminal_logger(monkeypatch, tmp_path)
