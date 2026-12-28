#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#22600 -- the tracked files one pre-commit hook selects, so CI lints exactly what the hook lints.

``_gate-code-quality.yml`` used to run black, isort, flake8 and autoflake over three hard-coded directories
while the hooks run repo-wide, so ``main`` could hold files its own hooks reject (two did, on 2026-12-15) and
nothing in CI said so. The scope is now stated once, in ``.pre-commit-config.yaml``, and CI reads it here:

    python3 tools/lint/hook_scope.py black -- python3 -m black --check --line-length=120

Selection is pre-commit's own: ``git ls-files``, the top-level ``exclude``, the hook's ``files`` and ``exclude``
(``re.search`` on the repo-relative path, ``(?x)`` honoured), and the hook's ``types``. Every hook this serves
(black, isort, flake8, autoflake) selects ``python``, taken here as ``*.py`` / ``*.pyi``. Symlinks and
submodules are not files pre-commit lints, so they are dropped. Measured on 2026-12-15: no tracked extensionless
file carries a Python shebang, so the shebang branch of the ``python`` type selects nothing today.

A hook is addressed by ``alias`` when it has one, else ``id`` (``flake8`` and ``flake8-undefined-names`` share an
id). An unknown or duplicated key, or a hook that selects no file, exits 2: an empty list read as "clean" is the
failure this module exists to remove.
"""

from __future__ import annotations

import logging
import pathlib
import re
import subprocess  # nosec B404  # argv from the caller's own workflow step, no shell
import sys
from typing import Any, Sequence

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import _scan_helpers  # noqa: E402
import yaml  # noqa: E402

logger = logging.getLogger(__name__)

CONFIG_NAME = ".pre-commit-config.yaml"
PYTHON_SUFFIXES = (".py", ".pyi")
_BATCH = 500
_GIT_FILE_MODES = ("100644", "100755")


class HookScopeError(Exception):
    """The hook cannot be resolved, or resolves to no file."""


def load_config(root: pathlib.Path) -> dict[str, Any]:
    return yaml.safe_load((root / CONFIG_NAME).read_text(encoding="utf-8"))


def find_hook(config: dict[str, Any], key: str) -> dict[str, Any]:
    """The one hook whose ``alias`` (else ``id``) is *key*."""
    found = [
        hook
        for repo in config.get("repos", [])
        for hook in repo.get("hooks", [])
        if hook.get("alias", hook.get("id")) == key
    ]
    if len(found) != 1:
        raise HookScopeError(f"hook key {key!r} matches {len(found)} hooks in {CONFIG_NAME}; expected exactly 1")
    return found[0]


def _pattern(value: str | None) -> re.Pattern[str] | None:
    return re.compile(value) if value else None


def selects(path: str, config: dict[str, Any], hook: dict[str, Any]) -> bool:
    """Whether pre-commit would hand *path* to *hook* (pure: no filesystem, no git)."""
    if not path.endswith(PYTHON_SUFFIXES):
        return False
    top_exclude = _pattern(config.get("exclude"))
    files = _pattern(hook.get("files"))
    exclude = _pattern(hook.get("exclude"))
    if top_exclude and top_exclude.search(path):
        return False
    if files and not files.search(path):
        return False
    return not (exclude and exclude.search(path))


def scope(root: pathlib.Path, key: str) -> list[str]:
    """Tracked files hook *key* selects. Raises :class:`HookScopeError` when there are none."""
    config = load_config(root)
    hook = find_hook(config, key)
    rows = _scan_helpers.tracked_modes(root, *(f"*{suffix}" for suffix in PYTHON_SUFFIXES))
    paths = [path for mode, path in rows if mode in _GIT_FILE_MODES and selects(path, config, hook)]
    if not paths:
        raise HookScopeError(f"hook {key!r} selects no tracked file; an empty scope is not a clean result")
    return paths


def run_over(argv: Sequence[str], paths: Sequence[str], root: pathlib.Path) -> int:
    """Run *argv* over *paths* in batches; the worst exit code wins.

    A tool killed by a signal has a negative ``returncode``; it maps to the shell's ``128 + signal`` so an
    OOM-killed linter is a failure, never the clean ``0`` a plain ``max`` would keep.
    """
    worst = 0
    for start in range(0, len(paths), _BATCH):
        done = subprocess.run([*argv, *paths[start : start + _BATCH]], cwd=str(root), check=False)  # nosec B603
        code = done.returncode
        worst = max(worst, 128 - code if code < 0 else code)
    return worst


def main(argv: list[str]) -> int:
    _scan_helpers.configure_logging(logger)
    if not argv:
        logger.error("usage: hook_scope.py <hook-key> [-- command ...]")
        return 2
    key, command = argv[0], argv[2:] if argv[1:2] == ["--"] else []
    root = _scan_helpers.project_root()
    try:
        paths = scope(root, key)
    except (HookScopeError, _scan_helpers.GitEnumerationFailed, _scan_helpers.EmptyEnumeration) as exc:
        logger.error("hook_scope: %s", exc)
        return 2
    logger.info("hook_scope: %s selects %d file(s)", key, len(paths))
    if not command:
        sys.stdout.write("\n".join(paths) + "\n")
        return 0
    return run_over(command, paths, root)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
