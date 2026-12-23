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


def _climb(node: ast.AST, bound: dict[str, int] | None = None) -> int | None:
    """Directories *node* climbs up from ``__file__`` along its receiver chain, or None if it is not derived from
    ``__file__``. ``parents[k]`` adds k+1, each ``.parent`` adds 1, so ``parents[2].parent`` composes to 4. A name
    resolves through *bound* (the module-level climbs assigned so far)."""
    if isinstance(node, ast.Name):
        return 0 if node.id == "__file__" else (bound or {}).get(node.id)
    if isinstance(node, ast.Attribute):
        inner = _climb(node.value, bound)
        return None if inner is None else inner + (node.attr == "parent")
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "parents":
        inner, index = _climb(node.value.value, bound), node.slice
        if inner is None or not (isinstance(index, ast.Constant) and isinstance(index.value, int)):
            return inner
        return inner + index.value + 1
    if isinstance(node, ast.BinOp):  # ``ROOT / "autobot-backend"`` keeps ROOT's climb
        depths = [d for d in (_climb(node.left, bound), _climb(node.right, bound)) if d is not None]
        return max(depths, default=None)
    if isinstance(node, ast.Call):
        receiver = [node.func.value] if isinstance(node.func, ast.Attribute) else []
        depths = [d for d in (_climb(n, bound) for n in [*receiver, *node.args]) if d is not None]
        return max(depths, default=None)
    return None


def _own_root_bootstraps(source: str) -> list[int]:
    """Lines of a private repo-root bootstrap: a module-level ``_REPO_ROOT`` / ``REPO_ROOT`` assignment that
    climbs from ``__file__``, or a ``sys.path.insert/append`` whose argument climbs from ``__file__`` to the repo
    root (directly, or through a module-level name bound at that point, e.g. ``ROOT = Path(__file__)...``).
    Statements are read in execution order, so a later rebinding does not hide an earlier insertion. A
    shallower climb (a script's own or sibling directory) is not a repo-root bootstrap."""
    tree = parse_cache.parse(source)
    bound: dict[str, int] = {}  # module-level name -> its __file__ climb, as of the statement being read
    hits = []
    for stmt in tree.body:
        for call in (n for n in ast.walk(stmt) if isinstance(n, ast.Call)):
            if ast.unparse(call.func) in ("sys.path.insert", "sys.path.append") and any(
                (_climb(arg, bound) or 0) >= _ROOT_DEPTH for arg in call.args
            ):
                hits.append(call.lineno)
        if isinstance(stmt, ast.Assign) and (depth := _climb(stmt.value, bound)) is not None:
            names = {t.id for t in stmt.targets if isinstance(t, ast.Name)}
            bound.update(dict.fromkeys(names, depth))
            if names & {"_REPO_ROOT", "REPO_ROOT"}:
                hits.append(stmt.lineno)
        elif isinstance(stmt, ast.Assign):
            for t in stmt.targets:
                if isinstance(t, ast.Name):
                    bound.pop(t.id, None)
    return sorted(set(hits))


# Scripts that still carry their own copy: what an open PR owns (one file, one PR) or what the
# sys.path-insert detector found after it was widened (#22566 tracks converting them). Shrink-only: convert it and delete its line; a new name is refused.
_FROZEN_COPIES = frozenset(
    {
        "export_service_keys.py",
        "gen_frontend_types.py",
        "generate_service_keys.py",
        "monitor_services.py",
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
        "monitor_services.py",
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
        ("import sys\nfrom pathlib import Path\nsys.path.insert(0, str(Path(__file__).parents[2].parent))\n", [3]),
        (
            "import sys\nfrom pathlib import Path\nROOT = Path(__file__).parents[3]\nsys.path.insert(0, str(ROOT))\nROOT = Path(__file__).parent\n",
            [4],
        ),
        ("import sys\nfrom pathlib import Path\nsys.path.insert(0, str(Path(__file__).parents[1].parent))\n", []),
        (
            "import sys\nfrom pathlib import Path\nHERE = Path(__file__).parent\nsys.path.insert(0, '/opt/x')\nprint(HERE)\n",
            [],
        ),
    ],
)
def test_the_guard_detects_other_private_bootstrap_shapes(planted, lines):
    assert _own_root_bootstraps(planted) == lines
