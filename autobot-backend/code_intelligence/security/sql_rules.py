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
from typing import Dict, Iterator, List, Set, Tuple

from autobot_shared.ast_own_scope import owned_nodes
from code_intelligence.shared.ast_names import get_call_name
from code_intelligence.shared.scope_walk import bound_names, read_names

from .constants import SecuritySeverity, VulnerabilityType
from .finding import SecurityFinding, build_security_finding

_SQL_CALLS = frozenset({"execute", "executemany", "executescript", "raw", "rawquery"})
# These words read as SQL anywhere in the text.
_SQL_WORD_RE = re.compile(r"(?i)\b(select|insert|update|delete|drop|alter|create|pragma|from|where)\b")

# The other statement words are ordinary English too. They count only when the text opens with them and
# goes on the way the statement does. ``{}`` is a value put into the text, _N a name written or put in.
_N = r'(?:\{\}|[\w."\[\]]+)'
_SETTINGS = (
    "search_path|statement_timeout|lock_timeout|work_mem|timezone|client_encoding|sql_mode|autocommit|"
    "foreign_keys|foreign_key_checks"
)
_END = r"\s*(?:;|$)"
_STATEMENT_FORMS = (
    rf"truncate\s+(?:table\s+)?(?:only\s+)?{_N}\s*(?:,|;|$|cascade\b|restart\b|continue\b)",
    r"(?:grant|revoke)\s+(?:all|usage|execute|connect|temporary|\{\})\b[\w, {}]*\b(?:on|to|from)\s",
    rf"set\s+(?:(?:session|local|global)\s+)?(?:{_N}\s*=|(?:\{{\}}|{_SETTINGS})\s+to\b|"
    r"(?:role|transaction|constraints|names|time\s+zone|search_path|session\s+authorization)\b)",
    r"show\s+(?:full\s+)?(?:tables|databases|columns|indexes|create|grants|variables|processlist|schemas|"
    rf"{_SETTINGS}|server_version)\b",
    rf"vacuum(?:\s+(?:full|freeze|verbose|analyze))*\s+{_N}\s*(?:;|$|\()",
    r"(?:replace|merge|upsert)\s+into\s",
    rf"copy\s+{_N}(?:\s*\([^)]*\))?\s+(?:from|to)\s+(?:stdin|stdout|program|')",
    r"explain\s+(?:analy[sz]e\b|query\s+plan\b|verbose\b|\()",
    rf"analyze\s+(?:table|verbose)\s+{_N}{_END}",
    r"reindex\s+(?:table|index|database|schema|system)\b",
    r"(?:attach|detach)\s+database\s",
    rf"savepoint\s+{_N}{_END}",
    r"rollback\s+(?:to\s+savepoint|transaction\s+to)\b",
    r"release\s+savepoint\b",
    r"lock\s+tables?\b",
    rf"call\s+{_N}\s*\(",
    r"refresh\s+materialized\s+view\b",
    rf"(?:listen|unlisten|notify)\s+{_N}\s*(?:;|$|,\s*')",
    r"reset\s+(?:all|role|session|search_path)\b",
    r"exec(?:ute)?\s+(?:sp_|xp_|\[?dbo\]?\.)",
    rf"declare\s+(?:@|{_N}\s+(?:cursor|table)\b)",
    r"fetch\s+(?:next|forward|all|\d+)\s+(?:from|in)\s",
    rf"prepare\s+{_N}(?:\s*\([^)]*\))?\s+as\s",
    rf"deallocate\s+(?:prepare\s+)?{_N}{_END}",
    rf"cluster\s+(?:verbose\s+)?{_N}\s+using\s",
    rf"checkpoint{_END}",
    r"discard\s+(?:all|plans|sequences|temp)\b",
    r"describe\s+table\s",
    r"rename\s+(?:table|column|index)\s",
    r"comment\s+on\s+(?:table|column|index|view|schema|database|function|type)\s",
)
_STATEMENT_RE = re.compile(rf"(?is)^\s*(?:{'|'.join(_STATEMENT_FORMS)})")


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


def _assignments(scope: ast.AST) -> Dict[str, List[ast.expr | None]]:
    """Every value each name of *scope* gets; ``None`` stands for a value from outside."""
    values: Dict[str, List[ast.expr | None]] = {}
    if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
        arguments = scope.args
        for arg in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs, arguments.vararg, arguments.kwarg]:
            if arg is not None:
                values[arg.arg] = [None]
    nodes = list(owned_nodes(scope))
    for node in nodes:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                for name in read_names(target) if not isinstance(target, ast.Subscript) else ():
                    values.setdefault(name, []).append(node.value if isinstance(target, ast.Name) else None)
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign, ast.NamedExpr, ast.For, ast.AsyncFor)):
            value = node.iter if isinstance(node, (ast.For, ast.AsyncFor)) else node.value
            for name in bound_names(node) if value is not None else ():
                values.setdefault(name, []).append(value)
    for node in nodes:
        func = node.func if isinstance(node, ast.Call) else None
        if isinstance(func, ast.Attribute) and func.attr in {"append", "extend"} and isinstance(func.value, ast.Name):
            if func.value.id in values:
                values[func.value.id].extend(node.args)
    return values


def _safe_names(scope: ast.AST, inherited: Set[str]) -> Set[str]:
    """Names that hold only fixed text in *scope*; a local name hides an inherited one."""
    values = _assignments(scope)
    safe = inherited - set(values)
    grew = True
    while grew:
        grew = False
        for name, assigned in values.items():
            if name not in safe and all(value is not None and _is_safe(value, safe) for value in assigned):
                safe.add(name)
                grew = True
    return safe


def _queries(scope: ast.AST, inherited: Set[str]) -> Iterator[Tuple[ast.Call, Set[str]]]:
    """Each SQL call with the fixed names its own function sees."""
    safe = _safe_names(scope, inherited)
    for node in owned_nodes(scope):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            yield from _queries(node, safe)
        elif isinstance(node, ast.Call) and node.args:
            if (get_call_name(node) or "").rsplit(".", 1)[-1] in _SQL_CALLS:
                yield node, safe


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


def _statement_text(query: ast.expr) -> str:
    """The text *query* writes out, from its start; a value put into it stands as ``{}``."""
    if isinstance(query, ast.Constant):
        return str(query.value)
    if isinstance(query, ast.JoinedStr):
        return "".join(str(part.value) if isinstance(part, ast.Constant) else "{}" for part in query.values)
    if isinstance(query, ast.BinOp):
        left = _statement_text(query.left)
        return left if isinstance(query.op, ast.Mod) else left + _statement_text(query.right)
    if isinstance(query, ast.Call) and isinstance(query.func, ast.Attribute) and query.func.attr == "format":
        return _statement_text(query.func.value)
    return "{}"


def _reads_as_sql(query: ast.expr) -> bool:
    return bool(_STATEMENT_RE.search(_statement_text(query))) or any(
        isinstance(node, ast.Constant) and isinstance(node.value, str) and _SQL_WORD_RE.search(node.value)
        for node in ast.walk(query)
    )


def find_sql_injection(file_path: str, lines: List[str], tree: ast.AST) -> Iterator[SecurityFinding]:
    """Calls that run SQL text assembled from values."""
    for node, safe in _queries(tree, set()):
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
