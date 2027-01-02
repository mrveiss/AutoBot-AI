# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Credentials written into code, judged on the string values the code assigns (#24524).

Comments, docstrings and call results (``input()``, ``getpass()``,
``os.getenv()``) are not values written into the code. An f-string is judged on
its written text, each interpolated part standing as ``{}``.
"""

import ast
import re
from typing import Iterator, List, Set, Tuple

from .constants import PLACEHOLDER_PATTERNS, SecuritySeverity, VulnerabilityType
from .finding import SecurityFinding, build_security_finding
from .patterns import SECRET_PATTERNS

# The two patterns that describe a value by itself; the others describe ``name = value``.
_VALUE_MARKERS = ("PRIVATE", "://")
_NAMED_PATTERNS = [entry for entry in SECRET_PATTERNS if not any(mark in entry[0] for mark in _VALUE_MARKERS)]
_PRIVATE_KEY_RE = re.compile(r"-----BEGIN\s+(RSA\s+)?PRIVATE\s+KEY-----\s*[A-Za-z0-9+/=]{16,}")
_DB_URL_RE = re.compile(r"(?i)(mongodb|postgresql|mysql|redis)://[^:@/\s]*:(?P<password>[^@/\s]+)@")
_NOT_A_SECRET = frozenset({"password", "passwd", "pass", "pwd", "secret", "token", "string", "str", "text"})
_MASK_MARKS = ("***", "redact")
# A named slot to be filled in, not a password that merely holds ``{`` or ``<``.
_TEMPLATE_RE = re.compile(r"\$\{[^}]*\}|\{\{[^}]*\}\}|\{[A-Za-z_][\w.]*\}|\{\}|<[A-Za-z][\w .-]*>|%\(\w+\)s|%s")


def _is_example(value: str) -> bool:
    lower = value.lower()
    if lower in _NOT_A_SECRET or not value.strip("*.x-") or any(mark in lower for mark in _MASK_MARKS):
        return True
    return bool(_TEMPLATE_RE.search(value))


def _named(target: ast.AST) -> str | None:
    """The name a value is stored under: a variable, attribute, string key or keyword."""
    if isinstance(target, ast.Name):
        return target.id
    if isinstance(target, ast.Attribute):
        return target.attr
    if isinstance(target, ast.Constant) and isinstance(target.value, str):
        return target.value
    return _named(target.slice) if isinstance(target, ast.Subscript) else None


def _pairs(node: ast.AST) -> Iterator[Tuple[str | None, ast.expr | None]]:
    """``(name, value)`` for every way a statement or expression names a value."""
    if isinstance(node, ast.Assign):
        yield from ((_named(target), node.value) for target in node.targets)
    elif isinstance(node, ast.AnnAssign):
        yield _named(node.target), node.value
    elif isinstance(node, ast.keyword):
        yield node.arg, node.value
    elif isinstance(node, ast.Dict):
        # Only written-out keys: ``{Kind.PASSWORD: "..."}`` maps an enum member, it stores no credential.
        pairs = zip(node.keys, node.values)
        yield from ((_named(key), value) for key, value in pairs if isinstance(key, ast.Constant))
    elif isinstance(node, ast.Compare):
        yield _named(node.left), node.comparators[0]
    elif isinstance(node, ast.arguments):
        positional = node.posonlyargs + node.args
        yield from ((arg.arg, value) for arg, value in zip(positional[::-1], node.defaults[::-1]))
        yield from ((arg.arg, value) for arg, value in zip(node.kwonlyargs, node.kw_defaults))


def _enum_values(tree: ast.AST) -> Set[int]:
    """One-lowercase-word values of enum members: they name a kind, they are not secrets."""
    found: Set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        if not any((_named(base) or "").endswith("Enum") for base in node.bases):
            continue
        for member in node.body:
            value = member.value if isinstance(member, ast.Assign) else None
            if isinstance(value, ast.Constant) and re.fullmatch(r"[a-z_]+", str(value.value)):
                found.add(id(value))
    return found


def _skipped_strings(tree: ast.AST) -> Set[int]:
    """Docstrings, bare strings and the literal parts of f-strings, which are read as one text."""
    found: Set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr):
            found.add(id(node.value))
        elif isinstance(node, ast.JoinedStr):
            found.update(id(part) for part in node.values)
    return found


def _named_secrets(tree: ast.AST) -> Iterator[Tuple[ast.expr, VulnerabilityType, str]]:
    """Literals stored under a credential's name."""
    enum_values = _enum_values(tree)
    for node in ast.walk(tree):
        for name, value in _pairs(node):
            if name is None or not isinstance(value, ast.Constant) or not isinstance(value.value, str):
                continue
            if id(value) in enum_values or value.value.lower() == name.lower() or _is_example(value.value):
                continue
            written = f'{name} = "{value.value}"'
            for pattern, vuln_type, cwe_id in _NAMED_PATTERNS:
                match = re.search(pattern, written)
                if match and not any(mark in match.group().lower() for mark in PLACEHOLDER_PATTERNS):
                    yield value, vuln_type, cwe_id


def _written_text(node: ast.AST) -> str | None:
    """The string *node* writes out; an interpolated part of an f-string stands as ``{}``."""
    if isinstance(node, ast.JoinedStr):
        return "".join(str(part.value) if isinstance(part, ast.Constant) else "{}" for part in node.values)
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _valued_secrets(tree: ast.AST) -> Iterator[Tuple[ast.expr, VulnerabilityType, str]]:
    """Strings that are a secret whatever their name: a key body, a URL with a password."""
    skipped = _skipped_strings(tree)
    for node in ast.walk(tree):
        text = _written_text(node)
        if text is None or id(node) in skipped:
            continue
        if _PRIVATE_KEY_RE.search(text):
            yield node, VulnerabilityType.HARDCODED_SECRET, "CWE-321"
        url = _DB_URL_RE.search(text)
        if url and not _is_example(url.group("password")):
            if not any(mark in url.group().lower() for mark in PLACEHOLDER_PATTERNS):
                yield node, VulnerabilityType.HARDCODED_PASSWORD, "CWE-259"


def find_hardcoded_secrets(file_path: str, lines: List[str], tree: ast.AST) -> Iterator[SecurityFinding]:
    """One finding per literal and kind."""
    seen: Set[Tuple[int, VulnerabilityType]] = set()
    for node, vuln_type, cwe_id in [*_named_secrets(tree), *_valued_secrets(tree)]:
        if (id(node), vuln_type) in seen:
            continue
        seen.add((id(node), vuln_type))
        yield build_security_finding(
            file_path,
            lines,
            node,
            vuln_type,
            SecuritySeverity.HIGH,
            "Potential hardcoded credential detected",
            "Use environment variables or secrets manager",
            cwe_id,
            0.8,
            secure_alternative="os.getenv('SECRET_NAME') or use secrets manager",
            false_positive_risk="medium",
        )
