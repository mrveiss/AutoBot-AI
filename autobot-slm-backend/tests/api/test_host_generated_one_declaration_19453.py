# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Host-generated paths are declared ONCE, in ``deploy_artifacts`` (#19443, #19453, #20022).

Split out of ``test_resolve_deletion_guard_13851.py``, which is at the file-size limit. Every tracked,
non-test ``.py`` under ``autobot-slm-backend`` is read. A layout member is a ``SLM_FRONTEND_*`` constant
(by name or attribute), any name bound to one (import alias or assignment), or a string the map declares.
Two members in one set, tuple, list or dict-key literal is a second declaration, and so are two named
one-member literals that hold different members.

Out of scope, because one file's syntax does not give the value: a name imported from a module that
re-exports a constant under another name, a string built at run time (f-string, ``+``, ``.add``), and
copies split across files. Shell and Ansible mirrors are held by ``repo_tests/slm_frontend_publish_contract.py``.
"""

import ast
import fnmatch
import importlib.util
import re
from pathlib import Path

from autobot_shared.testfile_names import is_test_filename
from tools.lint._scan_helpers import tracked_paths

_BACKEND = Path(__file__).resolve().parents[2]
_HOME = "services/deploy_artifacts.py"
_COLLECTION_WRAPPERS = frozenset({"set", "frozenset", "tuple", "list", "dict"})

#: ``(file, members)`` of each literal that reads the layout and does not declare it. Exact: a gone one fails.
LEGITIMATE_USES = [
    # the prune reads both links to keep the bundles they point at
    ("services/slm_frontend_build.py", ("current", "previous")),
]


def _load_deploy_artifacts():
    """The real module: the root conftest stubs ``services.*``."""
    spec = importlib.util.spec_from_file_location("_one_declaration_deploy_artifacts", _BACKEND / _HOME)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_DA = _load_deploy_artifacts()


def _member(node: ast.AST | None, bound: dict[str, str]) -> str | None:
    """The layout value *node* stands for, or None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        patterns = set().union(*_DA.HOST_GENERATED_PATHS.values())
        return node.value if any(fnmatch.fnmatchcase(node.value, p) for p in patterns) else None
    name = getattr(node, "id", None) or getattr(node, "attr", None)
    if name is None:
        return None
    if name.startswith("SLM_FRONTEND_"):
        return getattr(_DA, name, name)
    return bound.get(name) if isinstance(node, ast.Name) else None


def _bound_names(tree: ast.Module) -> dict[str, str]:
    """``{local name: layout value}`` for import aliases and plain assignments, whatever the name."""
    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name.startswith("SLM_FRONTEND_"):
                    bound[alias.asname or alias.name] = getattr(_DA, alias.name, alias.name)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign | ast.AnnAssign):
            value = _member(node.value, bound)
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if value is not None:
                bound.update({t.id: value for t in targets if isinstance(t, ast.Name)})
    return bound


def _members(node: ast.AST | None, bound: dict[str, str]) -> list[str]:
    """Layout members of a set/tuple/list literal or of a dict literal's keys."""
    if isinstance(node, ast.Call) and getattr(node.func, "id", "") in _COLLECTION_WRAPPERS and len(node.args) == 1:
        node = node.args[0]
    elements: list[ast.expr | None] | list[ast.expr]
    if isinstance(node, ast.Dict):
        elements = node.keys
    elif isinstance(node, ast.Set | ast.Tuple | ast.List):
        elements = node.elts
    else:
        return []
    return [value for value in (_member(e, bound) for e in elements) if value is not None]


def _declarations(source: str) -> list[tuple[int, tuple[str, ...]]]:
    """``(line, members)`` of each second declaration: one literal with 2+, or split named literals."""
    tree = ast.parse(source)
    bound = _bound_names(tree)
    found: list[tuple[int, tuple[str, ...]]] = []
    split: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Set | ast.Tuple | ast.List | ast.Dict):
            members = _members(node, bound)
            if len(members) >= 2:
                found.append((node.lineno, tuple(sorted(members))))
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            members = _members(node.value, bound)
            if len(members) == 1:
                split.setdefault(members[0], node.lineno)
    if len(split) >= 2:
        found.append((min(split.values()), tuple(sorted(split))))
    return sorted(found)


def _scanned() -> list[str]:
    """Backend-relative path of every tracked non-test module, at any depth."""
    prefix = f"{_BACKEND.name}/"
    rels = [path.removeprefix(prefix) for path in tracked_paths(_BACKEND.parent, f"{prefix}*.py")]
    return [r for r in rels if "tests" not in Path(r).parts[:-1] and not is_test_filename(Path(r).name)]


def test_host_generated_map_has_one_definition_and_no_component_predicate() -> None:
    """A second per-component generated-path predicate or declaration fails here (#19443)."""
    offenders, declared = [], []
    rels = _scanned()
    assert {_HOME, "services/slm_frontend_build.py", "user_management/__init__.py"} <= set(rels)
    for rel in rels:
        if rel == _HOME:
            continue
        text = (_BACKEND / rel).read_text(encoding="utf-8")
        if re.search(r"^HOST_GENERATED_PATHS\b", text, re.M):
            offenders.append(f"{rel}: second map")
        if re.search(r"component\s*==\s*[\"']autobot-slm-frontend[\"'].*(startswith|_BUILD_PREFIX|RELEASE)", text):
            offenders.append(f"{rel}: component-specific release predicate")
        if "is_release_artifact" in text or "SLM_FRONTEND_RELEASE_EXCLUDES" in text:
            offenders.append(f"{rel}: removed per-component predicate")
        declared += [(rel, members) for _line, members in _declarations(text)]
    assert not offenders, offenders
    assert sorted(declared) == sorted(LEGITIMATE_USES), f"re-declared release layout, or a stale entry: {declared}"


def _lines(source: str) -> list[int]:
    return [line for line, _members_found in _declarations(source)]


def test_a_redeclared_release_layout_is_flagged_and_a_lookup_is_not() -> None:
    """#19453: full_tree_drift kept its own _BUILD_BUNDLE_NAMES set; is_host_generated is the lookup."""
    copy = "NAMES = frozenset({SLM_FRONTEND_CURRENT_LINK, SLM_FRONTEND_PREVIOUS_LINK})\n"
    assert _lines(copy) == [1]
    assert _lines("NAMES = (SLM_FRONTEND_LEGACY_DIR, SLM_FRONTEND_CURRENT_LINK)\n") == [1]
    assert _lines("ok = is_host_generated(component, name)\n") == []
    assert _lines('NAMES = {"dist", "current"}\n') == [1]
    assert _lines('NAMES = (".validation_vars", "filtered-requirements-gpu.txt")\n') == [1]
    assert _lines('ok = {"current", "pending"}\nalso = ("src", "docs")\n') == []


def test_renamed_constants_and_import_aliases_are_flagged() -> None:
    aliased = "from services.deploy_artifacts import SLM_FRONTEND_CURRENT_LINK as A\n"
    aliased += "from services.deploy_artifacts import SLM_FRONTEND_PREVIOUS_LINK as B\nNAMES = (A, B)\n"
    assert _lines(aliased) == [3]
    assert _lines('LIVE = "current"\nOLD = "previous"\nNAMES = [LIVE, OLD]\n') == [3]
    assert _lines('LIVE = "web"\nOLD = "api"\nNAMES = [LIVE, OLD]\n') == []


def test_attribute_access_is_flagged() -> None:
    source = "NAMES = {da.SLM_FRONTEND_CURRENT_LINK, da.SLM_FRONTEND_PREVIOUS_LINK}\n"
    assert _lines(source) == [1]
    assert _lines("NAMES = {da.OTHER, da.MORE}\n") == []


def test_dict_keys_are_flagged_and_dict_values_are_not() -> None:
    assert _lines('NAMES = {"dist": 1, "current": 2}\n') == [1]
    assert _lines('ok = {"state": "current", "was": "previous"}\n') == []


def test_split_copies_are_flagged() -> None:
    assert _lines('A = {"dist"}\nB = {"current"}\n') == [1]
    assert _lines('A = {"dist"}\nB = {"dist"}\n') == [], "one member, however often, is not the layout"
