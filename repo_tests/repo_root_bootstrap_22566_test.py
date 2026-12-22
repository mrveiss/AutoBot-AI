# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The infrastructure scripts share one repo-root ``sys.path`` bootstrap (#22566).

``repo_root_bootstrap`` is the one copy; a script in the directory that re-adds its own
``sys.path.insert(0, <repo root>)`` block fails here. The three scripts that carried the copy are
pinned by name, and the directory sweep catches the same shape in any other top-level script.
"""

from __future__ import annotations

import ast
import subprocess
import sys

import pytest
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import base_text, literal_in

_SCRIPTS = repo_root() / "autobot-infrastructure/shared/scripts"
_HELPER = "repo_root_bootstrap.py"
_USERS = ("deployment_registry.py", "deployment_rollback.py", "secrets_manager.py")


def _own_root_bootstraps(source: str) -> list[int]:
    """Lines of a module-level ``_REPO_ROOT`` / ``REPO_ROOT`` assignment that climbs from ``__file__``."""
    hits = []
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id in ("_REPO_ROOT", "REPO_ROOT") for t in node.targets
        ):
            if "__file__" in ast.unparse(node.value):
                hits.append(node.lineno)
    return hits


# Scripts that still carry their own copy: only what an open PR owns (one file, one PR), so it
# cannot be converted here. Shrink-only: convert it and delete its line; a new name is refused.
_FROZEN_COPIES = frozenset({"validation_dashboard_generator.py"})
# What this file may declare when it is introduced (no base copy to compare with): at most this set.
_INTRODUCTION_SET = frozenset({"validation_dashboard_generator.py"})


def test_helper_puts_the_repo_root_on_sys_path_idempotently():
    code = (
        "import sys; sys.path[:] = [p for p in sys.path if p != %r]; "
        "import repo_root_bootstrap as b, importlib; importlib.reload(b); "
        "assert sys.path.count(str(b.REPO_ROOT)) == 1; "
        "from autobot_shared.script_output import print_step"
    ) % str(repo_root())
    result = subprocess.run([sys.executable, "-c", code], cwd=_SCRIPTS, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("name", _USERS)
def test_scripts_use_the_helper_not_their_own_copy(name):
    source = (_SCRIPTS / name).read_text(encoding="utf-8")
    assert "import repo_root_bootstrap" in source
    assert _own_root_bootstraps(source) == []


def _offenders() -> set[str]:
    return {
        p.name
        for p in _SCRIPTS.glob("*.py")
        if p.name != _HELPER and _own_root_bootstraps(p.read_text(encoding="utf-8"))
    }


def test_no_new_script_carries_its_own_copy():
    new = _offenders() - _FROZEN_COPIES
    assert not new, f"use `import repo_root_bootstrap` instead of a private repo-root bootstrap: {sorted(new)}"


def test_frozen_copies_only_shrink():
    stale = _FROZEN_COPIES - _offenders()
    assert not stale, f"converted already; delete from _FROZEN_COPIES: {sorted(stale)}"


def test_frozen_copies_never_grow_past_main():
    """Shrink-only against the ratchet base, read fail-closed: an unreadable base raises, never skips."""
    rel = "repo_tests/repo_root_bootstrap_22566_test.py"
    source = base_text(repo_root(), rel)
    if source is None:  # a proven base commit without this file: the set is being introduced here
        assert (
            _FROZEN_COPIES <= _INTRODUCTION_SET
        ), f"introduced beyond the pinned set: {sorted(_FROZEN_COPIES - _INTRODUCTION_SET)}"
        return
    base = literal_in(source, "_FROZEN_COPIES")  # BaseHasNoTable if the base file lost the declaration
    assert _FROZEN_COPIES <= base, f"the frozen set may only shrink; added: {sorted(_FROZEN_COPIES - base)}"


def test_the_guard_detects_a_planted_copy():
    planted = "import sys\nfrom pathlib import Path\n_REPO_ROOT = Path(__file__).resolve().parents[3]\n"
    assert _own_root_bootstraps(planted) == [3]


def _load_helper():
    import importlib.util

    spec = importlib.util.spec_from_file_location("repo_root_bootstrap_under_test", _SCRIPTS / _HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "ahead, root_index, expected_backend_index",
    [(False, 0, 1), (True, 0, 0), (False, 2, 3), (True, 2, 2)],
)
def test_add_backend_to_path_is_placed_relative_to_where_the_root_sits(
    monkeypatch, ahead, root_index, expected_backend_index
):
    helper = _load_helper()
    root, backend = str(helper.REPO_ROOT), str(helper.REPO_ROOT / "autobot-backend")
    monkeypatch.setattr(sys, "path", ["/x0", "/x1", "/x2", "/x3"])
    sys.path.insert(root_index, root)
    assert sys.path.index(root) == root_index
    helper.add_backend_to_path(ahead_of_root=ahead)
    assert sys.path.index(backend) == expected_backend_index
    assert sys.path.count(backend) == 1


def test_add_backend_to_path_is_idempotent(monkeypatch):
    helper = _load_helper()
    helper.add_backend_to_path()
    before = list(sys.path)
    helper.add_backend_to_path(ahead_of_root=True)
    assert sys.path == before
