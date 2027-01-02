# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Rules about a whole module: file paths, weak ciphers, debug flags, weak randomness (#24524)."""

import ast
from typing import Dict, Iterator, List, Set, Tuple

from autobot_shared.ast_own_scope import owned_nodes
from code_intelligence.shared.ast_names import get_call_name, is_enum_class
from code_intelligence.shared.scope_walk import NodeContext, dotted_name, iter_in_context

from .constants import (
    DEBUG_MODE_VARS,
    INSECURE_RANDOM_FUNCS,
    WEAK_ENCRYPTION,
    SecuritySeverity,
    VulnerabilityType,
)
from .finding import SecurityFinding, build_security_finding

_CIPHERS = {"DES3": "3des", "DES": "des", "ARC4": "rc4", "Blowfish": "blowfish"}
_SENSITIVE_WORDS = frozenset({"token", "secret", "password", "key", "nonce", "salt", "otp", "session"})
# Calls that hand their arguments on in another shape; another call's arguments are inputs, not its value.
_CONVERSIONS = frozenset(
    "str int bytes bytearray repr hex oct bin format format_map join map encode b16encode b32encode b64encode "
    "urlsafe_b64encode hexlify sha1 sha224 sha256 sha384 sha512 sha3_256 sha3_512 blake2b blake2s md5".split()
)
# ``cache_key``, ``sort_key`` and the like find an entry; they are no secret.
_LOOKUP_KEYS = frozenset(
    "cache sort dict map lookup primary foreign partition shard redis row group queue lock".split()
)
_PATH_CLEANERS = frozenset({"abspath", "basename", "realpath", "secure_filename"})
_OPENERS = frozenset(f"{module}.open" for module in ("io", "aiofiles", "gzip", "bz2", "lzma", "codecs", "os"))


def _is_fixed(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, (ast.Name, ast.Attribute)):
        return (dotted_name(node) or "").rsplit(".", 1)[-1].isupper()
    if isinstance(node, ast.Call):
        return (get_call_name(node) or "").rsplit(".", 1)[-1] in _PATH_CLEANERS
    return False


def _built_from_values(path: ast.expr) -> bool:
    """An f-string or ``+`` expression with a part that is not fixed by the code."""
    if isinstance(path, ast.JoinedStr):
        return not all(_is_fixed(part.value) for part in path.values if isinstance(part, ast.FormattedValue))
    if isinstance(path, ast.BinOp) and isinstance(path.op, ast.Add):
        return any(_built_from_values(side) or not _is_text_safe(side) for side in (path.left, path.right))
    return False


def _is_text_safe(node: ast.expr) -> bool:
    return isinstance(node, (ast.BinOp, ast.JoinedStr)) or _is_fixed(node)


def _opened_path(call: ast.Call) -> ast.expr | None:
    """The path given to ``open``, a module's ``open`` (``_OPENERS``) or ``Path(...).open``."""
    func = call.func
    if isinstance(func, ast.Attribute) and func.attr == "open" and isinstance(func.value, ast.Call):
        owner = func.value
        return owner.args[0] if dotted_name(owner.func) in {"Path", "pathlib.Path"} and owner.args else None
    if dotted_name(func) not in _OPENERS | {"open"}:
        return None
    if call.args:
        return call.args[0]
    return next((keyword.value for keyword in call.keywords if keyword.arg in {"file", "filename", "path"}), None)


def find_path_traversal(file_path: str, lines: List[str], tree: ast.AST) -> Iterator[SecurityFinding]:
    """Files opened under a path assembled from values."""
    for node in ast.walk(tree):
        path = _opened_path(node) if isinstance(node, ast.Call) else None
        if path is None or not _built_from_values(path):
            continue
        yield build_security_finding(
            file_path,
            lines,
            node,
            VulnerabilityType.PATH_TRAVERSAL,
            SecuritySeverity.HIGH,
            "Potential path traversal vulnerability",
            "Validate and sanitize file paths",
            "CWE-22",
            0.7,
            secure_alternative="os.path.abspath() and check against allowed directory",
            false_positive_risk="medium",
        )


def _imported_ciphers(node: ast.AST) -> Iterator[str]:
    if isinstance(node, ast.Import):
        dotted = (alias.name.rpartition(".") for alias in node.names)
        yield from (name for package, _, name in dotted if package == "Crypto.Cipher" and name in _CIPHERS)
    elif isinstance(node, ast.ImportFrom) and node.module == "Crypto.Cipher":
        yield from (alias.name for alias in node.names if alias.name in _CIPHERS)
    elif isinstance(node, ast.Attribute) and node.attr in _CIPHERS and dotted_name(node.value) == "Crypto.Cipher":
        yield node.attr


def find_weak_encryption(file_path: str, lines: List[str], tree: ast.AST) -> Iterator[SecurityFinding]:
    """Broken symmetric ciphers taken from ``Crypto.Cipher``."""
    for node in ast.walk(tree):
        for module_name in _imported_ciphers(node):
            message, cwe_id = WEAK_ENCRYPTION[_CIPHERS[module_name]]
            yield build_security_finding(
                file_path,
                lines,
                node,
                VulnerabilityType.WEAK_ENCRYPTION,
                SecuritySeverity.HIGH,
                f"Weak encryption algorithm: {module_name}. {message}",
                "Use AES-256-GCM via cryptography.hazmat.primitives.ciphers",
                cwe_id,
                0.85,
                secure_alternative="from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes",
            )


def _settings_statements(node: ast.AST) -> Iterator[ast.AST]:
    """Module level and class bodies, where settings live; not function locals or enum members."""
    for child in owned_nodes(node):
        yield child
        if isinstance(child, ast.ClassDef) and not is_enum_class(child):
            yield from _settings_statements(child)


def find_debug_enabled(file_path: str, lines: List[str], tree: ast.AST) -> Iterator[SecurityFinding]:
    """``DEBUG = True`` or ``DEBUG = 1`` at module level or in a settings class."""
    for node in _settings_statements(tree):
        if (
            not isinstance(node, (ast.Assign, ast.AnnAssign))
            or not isinstance(node.value, ast.Constant)
            or node.value.value not in (True, 1)
        ):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if any(isinstance(t, ast.Name) and t.id.upper() in DEBUG_MODE_VARS for t in targets):
            yield build_security_finding(
                file_path,
                lines,
                node,
                VulnerabilityType.DEBUG_MODE_ENABLED,
                SecuritySeverity.MEDIUM,
                "Debug mode appears to be enabled",
                "Disable debug mode in production",
                "CWE-489",
                0.7,
                secure_alternative="DEBUG = os.getenv('DEBUG', 'false').lower() == 'true'",
                false_positive_risk="medium",
            )


def _destinations(node: ast.AST, function: ast.AST | None) -> List[str]:
    """The names a value computed inside *node* ends up under."""
    if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        return [(dotted_name(t) or "").rsplit(".", 1)[-1] for t in targets]
    if isinstance(node, ast.keyword):
        return [node.arg or ""]
    if isinstance(node, ast.Return) and isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return [function.name]
    return []


def _plain_assignments(contexts: List[NodeContext]) -> Dict[Tuple[int, str], List[ast.expr]]:
    """``(scope, name) -> values`` assigned to each plain name."""
    values: Dict[Tuple[int, str], List[ast.expr]] = {}
    for each in contexts:
        node = each.node
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if isinstance(target, ast.Name):
                    values.setdefault((id(each.function), target.id), []).append(node.value)
    return values


def _names_carried(node: ast.AST) -> Iterator[str]:
    """Names whose value goes into *node*; one that only picks an element by position does not."""
    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
        yield node.id
    children = list(ast.iter_child_nodes(node))
    if isinstance(node, ast.Call) and (get_call_name(node) or "").rsplit(".", 1)[-1] not in _CONVERSIONS:
        children = [node.func]  # ``connect(server)`` is not ``server``; ``value.upper()`` is still ``value``
    for child in children:
        if not (isinstance(node, ast.Subscript) and child is node.slice):
            yield from _names_carried(child)


def _calls_behind(holder: ast.AST, scope: int, values: Dict[Tuple[int, str], List[ast.expr]]) -> Iterator[int]:
    """Ids of the calls in *holder*, and in what was assigned to the names it carries."""
    pending, seen = [holder], set()
    while pending:
        node = pending.pop()
        yield from (id(child) for child in ast.walk(node) if isinstance(child, ast.Call))
        for name in set(_names_carried(node)) - seen:
            seen.add(name)
            pending.extend(values.get((scope, name), []))


def _names_a_secret(name: str) -> bool:
    words = set(name.lower().split("_"))
    found = _SENSITIVE_WORDS & words
    return bool(found) and not (found == {"key"} and words & _LOOKUP_KEYS)


def _sensitive_values(tree: ast.AST) -> Set[int]:
    """Ids of the calls whose result is stored or returned as something secret."""
    found: Set[int] = set()
    contexts = list(iter_in_context(tree))
    values = _plain_assignments(contexts)
    for each in contexts:
        pairs: List[Tuple[str, ast.AST]] = [(name, each.node) for name in _destinations(each.node, each.function)]
        if isinstance(each.node, ast.Dict):
            pairs = [(str(getattr(k, "value", "")), v) for k, v in zip(each.node.keys, each.node.values)]
        for name, holder in pairs:
            if _names_a_secret(name):
                found.update(_calls_behind(holder, id(each.function), values))
    return found


def find_insecure_random(file_path: str, lines: List[str], tree: ast.AST) -> Iterator[SecurityFinding]:
    """``random.*`` feeding a token, key, salt and the like; jitter and sampling are fine."""
    sensitive = _sensitive_values(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or id(node) not in sensitive:
            continue
        module, _, method = (get_call_name(node) or "").rpartition(".")
        if module != "random" or method not in INSECURE_RANDOM_FUNCS:
            continue
        yield build_security_finding(
            file_path,
            lines,
            node,
            VulnerabilityType.INSECURE_RANDOM,
            SecuritySeverity.LOW,
            "random module is not cryptographically secure",
            "Use secrets module for security-sensitive randomness",
            "CWE-330",
            0.7,
            secure_alternative="secrets.token_hex() or secrets.randbelow()",
            false_positive_risk="medium",
        )
