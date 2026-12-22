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
from repo_tests._reach import declare

from tools.lint import _parse_cache as parse_cache

_SCRIPTS = repo_root() / "autobot-infrastructure/shared/scripts"
_HELPER = "repo_root_bootstrap.py"


def _discover_scripts(root):
    """Every infrastructure script this guard sweeps for a private repo-root bootstrap."""
    return sorted((root / "autobot-infrastructure/shared/scripts").glob("*.py"))


#: 89 scripts (the helper included) on 2026-12-22.
SCRIPTS = declare(
    "repo-root-bootstrap-scripts",
    discover=_discover_scripts,
    floor=89,
    what="scripts swept for a private repo-root bootstrap (#22566)",
    roots=("autobot-infrastructure/shared/scripts",),
)
_USERS = ("deployment_registry.py", "deployment_rollback.py", "secrets_manager.py")


# Directories from this directory up to the repo root: ``Path(__file__).parents[3]`` / four ``.parent``.
_ROOT_DEPTH = 4


def _climb(node: ast.AST) -> int:
    """How many directories *node* (an expression over ``__file__``) climbs: ``parents[k]`` is k+1, each ``.parent`` 1."""
    depth = sum(isinstance(n, ast.Attribute) and n.attr == "parent" for n in ast.walk(node))
    for n in ast.walk(node):
        if isinstance(n, ast.Subscript) and ast.unparse(n.value).endswith(".parents"):
            index = n.slice
            depth = max(
                depth, index.value + 1 if isinstance(index, ast.Constant) and isinstance(index.value, int) else 0
            )
    return depth


def _own_root_bootstraps(source: str) -> list[int]:
    """Lines of a private repo-root bootstrap: a module-level ``_REPO_ROOT`` / ``REPO_ROOT`` assignment that
    climbs from ``__file__``, or a ``sys.path.insert/append`` whose argument climbs from ``__file__`` to the repo
    root (directly, or through any module-level name assigned from it, e.g. ``ROOT = Path(__file__)...``). A
    shallower climb (a script's own or sibling directory) is not a repo-root bootstrap."""
    tree = parse_cache.parse(source)
    deep = {}  # name -> assigned a __file__ climb of repo-root depth
    hits = []
    for node in tree.body:
        if isinstance(node, ast.Assign) and "__file__" in ast.unparse(node.value):
            names = {t.id for t in node.targets if isinstance(t, ast.Name)}
            deep.update({name: _climb(node.value) >= _ROOT_DEPTH for name in names})
            if names & {"_REPO_ROOT", "REPO_ROOT"}:
                hits.append(node.lineno)

    def reaches_root(arg: ast.AST) -> bool:
        if "__file__" in ast.unparse(arg) and _climb(arg) >= _ROOT_DEPTH:
            return True
        return any(isinstance(n, ast.Name) and deep.get(n.id) for n in ast.walk(arg))

    for call in ast.walk(tree):
        if (
            isinstance(call, ast.Call)
            and ast.unparse(call.func) in ("sys.path.insert", "sys.path.append")
            and any(reaches_root(arg) for arg in call.args)
            and call.lineno not in hits
        ):
            hits.append(call.lineno)
    return sorted(hits)


# Scripts that still carry their own copy: what an open PR owns (one file, one PR) or what the
# sys.path-insert detector found after it was widened (#22566 tracks converting them). Shrink-only: convert it and delete its line; a new name is refused.
_FROZEN_COPIES = frozenset(
    {
        "export_service_keys.py",
        "gen_frontend_types.py",
        "generate_service_keys.py",
        "validation_dashboard_generator.py",
        "verify-service-auth.py",
    }
)
# What this file may declare when it is introduced (no base copy to compare with): at most this set.
_INTRODUCTION_SET = frozenset(
    {
        "export_service_keys.py",
        "gen_frontend_types.py",
        "generate_service_keys.py",
        "validation_dashboard_generator.py",
        "verify-service-auth.py",
    }
)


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
        for p in SCRIPTS.examined(repo_root())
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


@pytest.mark.parametrize(
    "planted, lines",
    [
        (
            "import sys\nfrom pathlib import Path\nROOT = Path(__file__).resolve().parents[3]\nsys.path.insert(0, str(ROOT))\n",
            [4],
        ),
        ("import sys\nfrom pathlib import Path\nsys.path.insert(0, str(Path(__file__).parents[3]))\n", [3]),
        ("import sys\nfrom pathlib import Path\nHERE = Path(__file__).parent\nsys.path.append(str(HERE))\n", []),
        (
            "import sys\nfrom pathlib import Path\nsys.path.append(str(Path(__file__).parent.parent.parent.parent))\n",
            [3],
        ),
        (
            "import sys\nfrom pathlib import Path\nHERE = Path(__file__).parent\nsys.path.insert(0, '/opt/x')\nprint(HERE)\n",
            [],
        ),
    ],
)
def test_the_guard_detects_other_private_bootstrap_shapes(planted, lines):
    assert _own_root_bootstraps(planted) == lines
