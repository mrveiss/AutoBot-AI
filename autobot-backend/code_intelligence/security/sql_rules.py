# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""SQL text built from values that are not constants (#24524).

A query with ``%s`` or ``?`` and a parameter argument is parameterised; module
constants and generated ``?`` lists put no input into the text.
"""

import ast
import re
from typing import Iterator, List, Set

from code_intelligence.shared.ast_names import get_call_name

from .constants import SecuritySeverity, VulnerabilityType
from .finding import SecurityFinding, build_security_finding

_SQL_CALLS = frozenset({"execute", "executemany", "executescript", "raw", "rawquery"})
_SQL_WORD_RE = re.compile(r"(?i)\b(select|insert|update|delete|drop|alter|create|pragma|from|where)\b")


def _is_safe(node: ast.expr, safe: Set[str]) -> bool:
    """True when the text *node* yields is fixed by the code itself."""
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.Name):
        return node.id.isupper() or node.id in safe
    if isinstance(node, ast.Attribute):
        return node.attr.isupper()
    if isinstance(node, ast.JoinedStr):
        return all(_is_safe(part.value, safe) for part in node.values if isinstance(part, ast.FormattedValue))
    if isinstance(node, ast.BinOp):
        if isinstance(node.op, ast.Mult):
            return _is_safe(node.left, safe) or _is_safe(node.right, safe)
        return _is_safe(node.left, safe) and _is_safe(node.right, safe)
    if isinstance(node, ast.IfExp):
        return _is_safe(node.body, safe) and _is_safe(node.orelse, safe)
    if isinstance(node, (ast.List, ast.Tuple)):
        return all(_is_safe(item, safe) for item in node.elts)
    if isinstance(node, (ast.GeneratorExp, ast.ListComp)):
        return _is_safe(node.elt, safe)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "join":
        return _is_safe(node.func.value, safe) and all(_is_safe(arg, safe) for arg in node.args)
    return False


def _safe_names(tree: ast.AST) -> Set[str]:
    """Names every one of whose assignments in this file is fixed text."""
    values: dict = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    values.setdefault(target.id, []).append(node.value)
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)) and isinstance(node.target, ast.Name):
            values.setdefault(node.target.id, []).append(node.value)
    safe: Set[str] = set()
    grew = True
    while grew:
        grew = False
        for name, assigned in values.items():
            if name not in safe and all(value is not None and _is_safe(value, safe) for value in assigned):
                safe.add(name)
                grew = True
    return safe


def _built_how(query: ast.expr, safe: Set[str]) -> str | None:
    """How unfixed values get into *query*, or ``None`` when none do."""
    if isinstance(query, ast.JoinedStr):
        return None if _is_safe(query, safe) else "f-string in SQL query"
    if isinstance(query, ast.BinOp) and isinstance(query.op, (ast.Add, ast.Mod)):
        label = "String concatenation" if isinstance(query.op, ast.Add) else "String formatting"
        return None if _is_safe(query, safe) else f"{label} in SQL query"
    if isinstance(query, ast.Call) and isinstance(query.func, ast.Attribute) and query.func.attr == "format":
        values = [*query.args, *(keyword.value for keyword in query.keywords)]
        return None if all(_is_safe(value, safe) for value in values) else "format() in SQL query"
    return None


def _reads_as_sql(query: ast.expr) -> bool:
    return any(
        isinstance(node, ast.Constant) and isinstance(node.value, str) and _SQL_WORD_RE.search(node.value)
        for node in ast.walk(query)
    )


def find_sql_injection(file_path: str, lines: List[str], tree: ast.AST) -> Iterator[SecurityFinding]:
    """Calls that run SQL text assembled from values."""
    safe = _safe_names(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        if (get_call_name(node) or "").rsplit(".", 1)[-1] not in _SQL_CALLS:
            continue
        query = node.args[0]
        if isinstance(query, ast.Call) and get_call_name(query) in {"text", "sqlalchemy.text"} and query.args:
            query = query.args[0]
        how = _built_how(query, safe)
        if how is None or not _reads_as_sql(query):
            continue
        yield build_security_finding(
            file_path,
            lines,
            node,
            VulnerabilityType.SQL_INJECTION,
            SecuritySeverity.CRITICAL,
            f"Potential SQL injection: {how}",
            "Use parameterized queries",
            "CWE-89",
            0.85,
            secure_alternative='cursor.execute("SELECT * FROM users WHERE id = ?", (user_id,))',
        )
