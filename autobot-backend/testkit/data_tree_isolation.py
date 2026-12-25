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
  ``tmp_path``. The data root itself is isolated by ``repo_tests/data_root_isolation.py``, a root-conftest plugin,
  because this conftest only covers tests under ``autobot-backend/`` while the guard watches the whole session
  (#22259). It patches the SOURCES (the SSOT ``misc``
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

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from autobot_shared.paths import project_root, scrubbed_git_env
from testkit import data_tree_windows as windows_mod

_BACKEND_ROOT = project_root() / "autobot-backend"
_REPO_ROOT = project_root()
_DATA_TREES = (_REPO_ROOT / "data", _BACKEND_ROOT / "data")
_GIT_TIMEOUT_S = 60
_SNAPSHOT_KEY = pytest.StashKey[dict]()


def pytest_output_paths(config, trees=_DATA_TREES) -> frozenset[Path]:
    """Paths pytest itself was told to write (``--junitxml``): the file and any directory made for it under a tree."""
    xmlpath = getattr(config.option, "xmlpath", None)
    if not xmlpath:
        return frozenset()
    target = (Path(config.invocation_params.dir) / xmlpath).resolve()
    watched = [tree.resolve() for tree in trees]
    parents = {p for p in target.parents if any(p != tree and tree in p.parents for tree in watched)}
    return frozenset({target, *parents})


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
    """Every ``git status --porcelain -z`` entry, paths unquoted; ``None`` if git cannot answer."""
    try:
        done = subprocess.run(  # nosec B603 B607 -- fixed argv, read-only git status
            ["git", "-c", "core.quotepath=off", "status", "--porcelain", "-z", "--untracked-files=all"],
            cwd=repo_root, capture_output=True, text=True, timeout=_GIT_TIMEOUT_S, check=False,
            env=scrubbed_git_env(),
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return frozenset(e for e in _porcelain_z_entries(done.stdout) if (repo_root / e[3:]).resolve() not in ignore)


def _porcelain_z_entries(out: str) -> list[str]:
    """``XY path`` per NUL-separated porcelain entry; a rename/copy carries its source path in the next field."""
    fields, entries, i = out.split("\0"), [], 0
    while i < len(fields):
        field = fields[i]
        i += 2 if set(field[:2]) & set("RC") else 1  # skip the rename/copy source path
        if field:
            entries.append(field)
    return entries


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


def _list_paths(trees=_DATA_TREES) -> frozenset[str]:
    """Every path under the watched trees, roots included; names only (a ``scandir`` walk, no ``stat``)."""
    found: set[str] = set()
    stack = [str(t) for t in trees if t.is_dir()]
    while stack:
        top = stack.pop()
        found.add(top)
        try:
            with os.scandir(top) as entries:
                for entry in entries:
                    found.add(entry.path)
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
        except OSError:  # removed between listing and scanning
            continue
    return frozenset(found)


_WINDOW_NOTES = {
    "<collection>": "appeared before the first test",
    "<session end>": "appeared after the last scanned test, or in a crashed worker",
}


def _attribution_note(label: str) -> str:
    return _WINDOW_NOTES[label] if label in _WINDOW_NOTES else f"first seen after {label}"


def annotate_findings(findings: list[str], first_seen: dict[str, str], windows=()) -> list[str]:
    """Decorate each new or changed path: who first saw it, and which test's window holds its mtime."""
    out = []
    for finding in findings:
        kind, _, path = finding.partition(": ")
        if kind not in ("new", "changed"):
            out.append(finding)
            continue
        notes = [_attribution_note(first_seen[path])] if kind == "new" and path in first_seen else []
        notes.append(windows_mod.describe_writer(path, windows))
        out.append(f"{finding} ({'; '.join(notes)})")
    return out


class _Attribution:
    """Names the test that first made each new watched path appear (the per-process half of the guard)."""

    def __init__(self, config) -> None:
        self._config = config
        self._known = _list_paths()
        self.first_seen: dict[str, str] = {}
        self.windows: list[list] = []

    def _scan(self, label: str) -> None:
        current = _list_paths()
        for path in current - self._known:
            self.first_seen.setdefault(path, label)
        self._known = current

    def pytest_collection_finish(self, session):
        self._scan("<collection>")

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_protocol(self, item, nextitem):
        start_ns = time.time_ns()
        yield
        windows_mod.record_window(self.windows, item.nodeid, windows_mod.worker_id(self._config), start_ns)

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_teardown(self, item, nextitem):
        yield
        self._scan(item.nodeid)

    def pytest_sessionfinish(self, session, exitstatus):
        self._scan("<session end>")
        if hasattr(self._config, "workeroutput"):
            self._config.workeroutput["data_tree_first_seen"] = self.first_seen
            self._config.workeroutput[windows_mod.WORKEROUTPUT_KEY] = self.windows

    @pytest.hookimpl(optionalhook=True)  # xdist hook: unknown (and fatal to validate) when xdist is not loaded
    def pytest_testnodedown(self, node, error):
        shipped = getattr(node, "workeroutput", None) or {}
        for path, label in shipped.get("data_tree_first_seen", {}).items():
            self.first_seen.setdefault(path, label)
        self.windows.extend(shipped.get(windows_mod.WORKEROUTPUT_KEY, []))


def _report(session, findings: list[str]) -> None:
    listing = "\n  ".join(findings[:20])
    sys.stderr.write(f"\ntests changed the repo (isolate the store to tmp_path):\n  {listing}\n")
    session.exitstatus = pytest.ExitCode.TESTS_FAILED


def register_data_tree_guard(config) -> None:
    """Register the attribution (every process) and the snapshot + finish check (controller only).

    Idempotent (#22990): a second configure on the same config (the conftest reached again through the
    ``autobot-backend/backend`` symlink) must not re-register the plugins, which pluginmanager rejects.
    """
    if config.pluginmanager.get_plugin("data-tree-attribution") is not None:
        return
    config.pluginmanager.register(_Attribution(config), "data-tree-attribution")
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
            attribution = session.config.pluginmanager.get_plugin("data-tree-attribution")
            _report(
                session,
                annotate_findings(findings, attribution.first_seen, attribution.windows) if attribution else findings,
            )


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
        section, _, key = (path if isinstance(path, str) else ".".join(path)).partition(".")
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


@pytest.fixture(autouse=True)
def isolate_chat_data_paths(monkeypatch, tmp_path):
    """Point the data root, chat history directory, file and data dir at absolute paths under ``tmp_path``."""
    from autobot_shared.ssot_config import config as ssot
    from config.manager import ConfigManager

    chats, history = str(tmp_path / "chats"), str(tmp_path / "data" / "chat_history.json")
    monkeypatch.setattr(ssot.misc, "chats_directory", chats, raising=False)
    monkeypatch.setattr(ssot.misc, "chat_history_file", history, raising=False)
    overrides = {"chats_directory": chats, "chat_history_file": history}
    monkeypatch.setattr(ConfigManager, "get", _overriding_get(ConfigManager.get, overrides))
    monkeypatch.setattr(ConfigManager, "get_nested", _overriding_get_nested(ConfigManager.get_nested, overrides))
    _isolate_terminal_logger(monkeypatch, tmp_path)
