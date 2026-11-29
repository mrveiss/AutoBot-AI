# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The approval-chain fixture has one home, ``testkit/approval_chain.py`` (#22440).

Four test modules each defined ``chain(monkeypatch)`` and drifted apart (the audit record shape, the
patched audit writers). A fixture named ``chain`` or ``approval_chain`` defined as a function anywhere else
in ``autobot-backend`` fails here; importing the canonical one is an import, not a definition, and passes.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from testkit.approval_chain import ApprovalChain

BACKEND = Path(__file__).resolve().parents[1]
HOME = BACKEND / "testkit" / "approval_chain.py"
FIXTURE_NAMES = frozenset({"chain", "approval_chain"})
#: Not yet migrated: an open PR (#22411) edits the file, and one file goes in one PR. It may only shrink.
DEFERRED = frozenset({"services/kb_wipe_gate_21048_test.py"})


def _is_fixture(node: ast.AST) -> bool:
    for deco in getattr(node, "decorator_list", ()):
        target = deco.func if isinstance(deco, ast.Call) else deco
        if ast.unparse(target) in ("pytest.fixture", "fixture", "pytest_asyncio.fixture"):
            return True
    return False


def redefinitions(source: str) -> list[str]:
    """Names of fixtures in *source* that redefine the canonical approval-chain fixture."""
    return [
        node.name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name in FIXTURE_NAMES
        and _is_fixture(node)
    ]


def _scanned() -> list[Path]:
    return [p for p in BACKEND.rglob("*.py") if "node_modules" not in p.parts and p != HOME]


def _rel(path: Path) -> str:
    return path.relative_to(BACKEND).as_posix()


def test_no_module_redefines_the_approval_chain_fixture() -> None:
    files = _scanned()
    assert len(files) > 100, "instrument check: the scan must see the backend tree"
    offenders = [
        f"{p.relative_to(BACKEND)}::{name}" for p in files for name in redefinitions(p.read_text(encoding="utf-8"))
    ]
    assert not offenders, f"define the fixture only in testkit/approval_chain.py: {offenders}"


def test_a_deferred_module_still_carries_its_copy() -> None:
    stale = [d for d in DEFERRED if not redefinitions((BACKEND / d).read_text(encoding="utf-8"))]
    assert not stale, f"migrated: drop from DEFERRED: {stale}"


def test_a_module_local_chain_fixture_is_caught() -> None:
    bad = "import pytest\n\n@pytest.fixture\ndef chain(monkeypatch):\n    return []\n"
    assert redefinitions(bad) == ["chain"]
    assert redefinitions(bad.replace("def chain", "def approval_chain")) == ["approval_chain"]


def test_an_import_or_a_differently_named_fixture_is_not_a_redefinition() -> None:
    ok = "from testkit.approval_chain import approval_chain\nimport pytest\n\n@pytest.fixture\ndef wired(approval_chain):\n    return approval_chain\n"
    assert redefinitions(ok) == []


def test_the_fixture_records_audit_rows_in_the_order_written(approval_chain: ApprovalChain) -> None:
    import asyncio

    from services import approval_execution

    asyncio.run(approval_execution.audit_log("a.op", result="success"))
    assert approval_chain.operations == ["a.op"]
    assert approval_chain.audited[0][1] == {"result": "success"}
