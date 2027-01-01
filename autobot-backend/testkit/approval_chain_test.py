# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The approval-chain fixture has one home, ``testkit/approval_chain.py`` (#22440).

Test modules each defined their own ``chain(monkeypatch)`` and drifted apart (the audit record shape, the
patched audit writers). The guard keys on what the fixture DOES, not on its name: a pytest fixture whose body
both replaces ``approval_execution._REGISTRY`` / ``_PROPOSERS`` and patches ``ApprovalGateService._notify`` is
a copy, whatever it is called (``chain``, ``gate``, ``_isolated``). Importing the canonical one and wrapping it
in a thin module fixture is an import, not a definition, and passes.
"""

from __future__ import annotations

import ast
from pathlib import Path

from testkit.approval_chain import ApprovalChain, approval_chain  # noqa: F401 -- fixture

BACKEND = Path(__file__).resolve().parents[1]
HOME = BACKEND / "testkit" / "approval_chain.py"
REGISTRIES = frozenset({"_REGISTRY", "_PROPOSERS"})
NOTIFY = "_notify"
#: Not yet migrated: an open PR edits the file, and one file goes in one PR. It may only shrink.
DEFERRED: frozenset[str] = frozenset()


def _is_fixture(node: ast.AST) -> bool:
    for deco in getattr(node, "decorator_list", ()):
        target = deco.func if isinstance(deco, ast.Call) else deco
        if ast.unparse(target) in ("pytest.fixture", "fixture", "pytest_asyncio.fixture"):
            return True
    return False


def _names_touched(node: ast.AST) -> set[str]:
    """Attribute names and string literals in *node*: where ``setattr(mod, "_REGISTRY", ...)`` and ``mod._REGISTRY = ...`` meet."""
    names: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Attribute):
            names.add(child.attr)
        elif isinstance(child, ast.Constant) and isinstance(child.value, str):
            names.add(child.value.rsplit(".", 1)[-1])
    return names


def _is_chain_copy(node: ast.AST) -> bool:
    touched = _names_touched(node)
    return bool(touched & REGISTRIES) and NOTIFY in touched


def redefinitions(source: str) -> list[str]:
    """Names of fixtures in *source* that redefine the canonical approval-chain fixture."""
    return [
        node.name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_fixture(node) and _is_chain_copy(node)
    ]


def _scanned() -> list[Path]:
    return [p for p in BACKEND.rglob("*.py") if "node_modules" not in p.parts and p != HOME]


def _rel(path: Path) -> str:
    return path.relative_to(BACKEND).as_posix()


def _stale_deferrals(deferred: frozenset[str]) -> list[str]:
    """Deferred modules that no longer carry a copy, so their entry must go."""
    return [d for d in sorted(deferred) if not redefinitions((BACKEND / d).read_text(encoding="utf-8"))]


def test_no_module_redefines_the_approval_chain_fixture() -> None:
    files = _scanned()
    assert len(files) > 100, "instrument check: the scan must see the backend tree"
    offenders = [
        f"{_rel(p)}::{name}"
        for p in files
        if _rel(p) not in DEFERRED
        for name in redefinitions(p.read_text(encoding="utf-8"))
    ]
    assert not offenders, f"define the fixture only in testkit/approval_chain.py: {offenders}"


def test_a_deferred_module_still_carries_its_copy() -> None:
    stale = _stale_deferrals(DEFERRED)
    assert not stale, f"no longer carries a fixture copy, drop the migrated entry from DEFERRED: {stale}"


_COPY = """
import pytest

@pytest.fixture{args}
def {name}(monkeypatch):
    monkeypatch.setattr(approval_execution, "_REGISTRY", {{}})
    monkeypatch.setattr(approval_execution, "_PROPOSERS", {{}})
    monkeypatch.setattr(ApprovalGateService, "_notify", lambda *a: None)
"""


def test_the_stale_deferral_check_tells_a_copy_from_a_migrated_module(tmp_path: Path) -> None:
    """DEFERRED is empty, so the check above has nothing to read: planted entries show it still works."""
    copy = tmp_path / "copy_test.py"
    copy.write_text(_COPY.format(args="", name="chain"), encoding="utf-8")
    migrated = "services/kb_wipe_gate_21048_test.py"
    assert _stale_deferrals(frozenset({str(copy), migrated})) == [migrated]


def test_a_module_local_chain_fixture_is_caught() -> None:
    assert redefinitions(_COPY.format(args="", name="chain")) == ["chain"]


def test_a_renamed_autouse_copy_is_caught() -> None:
    assert redefinitions(_COPY.format(args="(autouse=True)", name="_isolated")) == ["_isolated"]


def test_a_direct_assignment_copy_is_caught() -> None:
    src = "import pytest\n\n@pytest.fixture\ndef g():\n    approval_execution._REGISTRY = {}\n    ApprovalGateService._notify = None\n"
    assert redefinitions(src) == ["g"]


def test_an_import_a_thin_wrapper_or_another_modules_registry_is_not_a_redefinition() -> None:
    ok = "from testkit.approval_chain import approval_chain\nimport pytest\n\n@pytest.fixture\ndef wired(approval_chain):\n    return approval_chain\n"
    other = '@pytest.fixture\ndef orphan(monkeypatch):\n    monkeypatch.setattr(orphan_storage, "_REGISTRY", {})\n'
    not_a_fixture = _COPY.replace("@pytest.fixture{args}\n", "")
    assert redefinitions(ok) == [] and redefinitions(other) == []
    assert redefinitions(not_a_fixture.format(name="helper")) == []


def test_the_fixture_records_audit_rows_in_the_order_written(approval_chain: ApprovalChain) -> None:  # noqa: F811
    import asyncio

    from services import approval_execution

    asyncio.run(approval_execution.audit_log("a.op", result="success"))
    assert approval_chain.operations == ["a.op"]
    assert approval_chain.audited[0][1] == {"result": "success"}
