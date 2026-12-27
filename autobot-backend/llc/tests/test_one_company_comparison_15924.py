# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A row's company is compared in one place, ``llc/company_scope.py`` (#15924).

Found by shape: ``row.company_id`` compared with ``==`` or ``!=``, with ``str()`` around one side or both, and
``!=`` without any. The files that still compare by hand are listed with their number, and a number only gets
smaller. All are routes; those in ``work_items.py`` wait for #15989. A new one uses ``belongs_to_company``, or a
loader that does (``load_authorized``, ``load_in_org``).

Not seen: ``==`` without ``str()``, which looks the same as a condition of a query, and a company held under
another name (``row["created_by_company_id"]`` in ``services/template.py``).
"""

from __future__ import annotations

import ast
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from autobot_shared.testfile_names import is_test_filename
from llc.company_scope import belongs_to_company

_LLC = Path(__file__).resolve().parent.parent

#: file -> hand-written comparisons left in it. Shrink-only.
_BY_HAND = {
    "api/api_keys.py": 1,
    "api/boards.py": 7,
    "api/findings.py": 1,
    "api/goals.py": 1,
    "api/sprints.py": 15,
    "api/work_item_comments.py": 1,
    "api/work_item_relations_routes.py": 1,
    "api/work_items.py": 24,
}


def _without_str(node: ast.AST) -> ast.AST:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "str" and node.args:
        return node.args[0]
    return node


def _is_company_of(node: ast.AST, *, model: bool) -> bool:
    """``x.company_id`` where *x* is a row (``goal``), or with *model* a mapped class (``LLCGoal``)."""
    return (
        isinstance(node, ast.Attribute) and node.attr == "company_id" and ast.unparse(node.value)[:1].isupper() is model
    )


def _compares_by_hand(node: ast.AST) -> bool:
    if not (isinstance(node, ast.Compare) and isinstance(node.ops[0], (ast.Eq, ast.NotEq))):
        return False
    sides = [node.left, node.comparators[0]]
    bare = [_without_str(side) for side in sides]
    if any(_is_company_of(side, model=True) for side in bare):
        return False  # a condition of a query
    if not any(_is_company_of(side, model=False) for side in bare):
        return False
    return bare != sides or isinstance(node.ops[0], ast.NotEq)


def _count(source: str) -> int:
    return sum(map(_compares_by_hand, ast.walk(ast.parse(source))))


def _found() -> dict[str, int]:
    paths = [path for path in sorted(_LLC.rglob("*.py")) if "tests" not in path.relative_to(_LLC).parts]
    counts = {
        path.relative_to(_LLC).as_posix(): _count(path.read_text(encoding="utf-8"))
        for path in paths
        if not is_test_filename(path.name)
    }
    return {name: count for name, count in counts.items() if count}


def test_the_hand_written_comparisons_are_the_listed_ones() -> None:
    """Equal, not at most: a scan that stopped finding them would otherwise pass."""
    assert _found() == _BY_HAND, "use belongs_to_company for a new one; lower the number when one is gone"


@pytest.mark.parametrize(
    ("source", "count"),
    [
        ("if str(row.company_id) != str(company_id): pass", 1),
        ("ok = row is not None and str(ctx.org_id) == str(row.company_id)", 1),
        ("if str(row.company_id) != company_id: pass", 1),
        ("if row.company_id != company_id: pass", 1),
        ("if str(company_id) != str(ctx.org_id): pass", 0),
        ("query.where(LLCGoal.company_id == str(row.company_id))", 0),
        ("query.where(LLCGoal.company_id == row.company_id)", 0),
        ("if not belongs_to_company(row, company_id): pass", 0),
    ],
)
def test_the_scan_knows_the_shape(source: str, count: int) -> None:
    assert _count(source) == count


def test_writing_one_comparison_back_by_hand_is_found() -> None:
    source = (_LLC / "kb/context_builder.py").read_text(encoding="utf-8")
    shared = "not belongs_to_company(work_item, company_id)"
    assert (source.count(shared), _count(source)) == (1, 0)
    assert _count(source.replace(shared, "str(work_item.company_id) != str(company_id)")) == 1


def test_only_a_row_of_the_company_matches() -> None:
    ours = uuid.uuid4()
    assert belongs_to_company(SimpleNamespace(company_id=ours), str(ours))
    assert belongs_to_company(SimpleNamespace(company_id=str(ours)), ours)
    assert belongs_to_company(SimpleNamespace(owner_id=ours), ours, column="owner_id")
    assert not belongs_to_company(SimpleNamespace(company_id=uuid.uuid4()), ours)
    assert not belongs_to_company(None, ours)
    assert not belongs_to_company(SimpleNamespace(company_id=None), None), "no company is not a company"
