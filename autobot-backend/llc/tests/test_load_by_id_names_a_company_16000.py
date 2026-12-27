# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A service function that loads a row by id alone must name a company (#16000).

Such a function is safe only while every caller checks the company first, and nothing in it says so; the next
caller forgets (#15952). The functions that are left are listed below. The list only gets shorter: give the
function a company to compare (``delete_guard.load_in_org``, ``WorkItemService._load_locked``) and remove its line.

What this does not see: a query built in several steps, and a function that names a company but does not compare it.
"""

from __future__ import annotations

import ast
from pathlib import Path

from autobot_shared.testfile_names import is_test_filename

_SERVICES = Path(__file__).resolve().parent.parent / "services"

#: ``file::function``. Each was read for #16000; the caller checks the company, or the row belongs to none.
_BY_ID_ALONE = {
    "attachment_files.py::lock_attachment_row",
    "board.py::get_board",
    "comment_wake_service.py::trigger_comment_wake",
    "delete_guard.py::lock_row",
    "goal.py::get",
    "handoff.py::_get_agent_held",
    "handoff.py::_get_and_validate_human",
    "handoff.py::get_brief",
    "label_service.py::get",
    "review_gate.py::get_policy_by_id",
    "routine_service.py::get",
    "slm_policy.py::fetch_slm_policy_json",
    "sprint_planning.py::load_sprint",
}


def _loads_by_id(node: ast.AST) -> bool:
    """``select(X).where(X.id == …)``, or ``session.get(X, …)``."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return False
    receiver = node.func.value
    if node.func.attr == "get":
        return isinstance(receiver, ast.Name) and receiver.id == "session"
    if node.func.attr != "where" or not (isinstance(receiver, ast.Call) and receiver.args):
        return False
    if ast.unparse(receiver.func).split(".")[-1] != "select":
        return False
    row_id = f"{ast.unparse(receiver.args[0])}.id"
    return any(isinstance(arg, ast.Compare) and ast.unparse(arg.left) == row_id for arg in node.args)


def _names_a_company(function: ast.AST) -> bool:
    """Whether the code, not a comment or docstring, has a name with ``company`` or ``org_id`` in it."""
    words = (getattr(n, "id", None) or getattr(n, "attr", None) or getattr(n, "arg", None) for n in ast.walk(function))
    return any("company" in word or "org_id" in word for word in words if word)


def _by_id_alone(source: str) -> list[str]:
    functions = (n for n in ast.walk(ast.parse(source)) if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef)))
    return [f.name for f in functions if any(map(_loads_by_id, ast.walk(f))) and not _names_a_company(f)]


def _found() -> set[str]:
    return {
        f"{path.relative_to(_SERVICES).as_posix()}::{name}"
        for path in sorted(_SERVICES.rglob("*.py"))
        if not is_test_filename(path.name)
        for name in _by_id_alone(path.read_text(encoding="utf-8"))
    }


def test_the_scan_sees_each_way_to_load_by_id() -> None:
    bad = (
        "async def a(session, i):\n    '''No company_id.'''\n    return select(Row).where(Row.id == i)\n"
        "async def b(session, i):\n    return sa.select(Row).where(Row.id == i).with_for_update()\n"
        "async def c(session, i):\n    return await session.get(Row, i)\n"
    )
    good = (
        "async def d(session, i, company_id):\n"
        "    return select(Row).where(Row.id == i, Row.company_id == company_id)\n"
        "async def e(session, i):\n    return select(Row).where(Row.parent_id == i)\n"
    )
    assert _by_id_alone(bad + good) == ["a", "b", "c"]


def test_no_new_service_function_loads_a_row_by_id_without_a_company() -> None:
    new = _found() - _BY_ID_ALONE
    assert not new, f"{sorted(new)} load a row by id and name no company: take one and compare it (#16000)"


def test_a_function_that_no_longer_does_it_leaves_the_list() -> None:
    gone = _BY_ID_ALONE - _found()
    assert not gone, f"{sorted(gone)} no longer load a row by id alone: remove them from the list"
