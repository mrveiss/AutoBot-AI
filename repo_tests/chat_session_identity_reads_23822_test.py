# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""No chat turn reads the user or company back from the shared session (#23822).

``session.metadata`` is one object for every turn of a chat, so a value read from it after an ``await`` can be
another turn's. A turn reads its own context instead (``chat_workflow.turn_identity``). This guard fails on a new
read of those keys, or a new ``.kb_principal()`` call, anywhere in ``chat_workflow``. Writing them stays allowed.
"""

from __future__ import annotations

import ast
from functools import lru_cache

from repo_tests._paths import repo_root

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache

_PACKAGE = repo_root() / "autobot-backend" / "chat_workflow"
_KEYS = frozenset({"user_id", "org_id", "company_id", "tenant_id"})

#: ``"file:qualified.function"`` with the reason. ``kb_principal`` defines the session's own principal; nothing in
#: ``chat_workflow`` calls it (the call rule below holds that), so no turn reads through it.
_EXCEPTIONS = frozenset({"models.py:WorkflowSession.kb_principal"})

# Measured when the guard landed. A walk that finds far fewer files reads clean because it read nothing.
_FILE_FLOOR = 90


def _is_session_metadata(node: ast.AST, aliases: set, in_session_class: bool) -> bool:
    """True when the expression *node* reads from a chat session's ``metadata``."""
    for part in ast.walk(node):
        if isinstance(part, ast.Name) and part.id in aliases:
            return True
        if isinstance(part, ast.Attribute) and part.attr == "metadata":
            base = ast.unparse(part.value)
            if "session" in base.lower() or (in_session_class and base == "self"):
                return True
        if isinstance(part, ast.Call) and ast.unparse(part.func) == "getattr" and len(part.args) > 1:
            if "session" in ast.unparse(part.args[0]).lower() and ast.unparse(part.args[1]) == "'metadata'":
                return True
    return False


def _read_of(node: ast.AST) -> ast.AST | None:
    """The mapping *node* reads an identity key from, or None when it is not such a read."""
    if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
        mapping, key = node.value, node.slice
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in {"get", "pop"}:
        mapping, key = node.func.value, node.args[0] if node.args else None
    else:
        return None
    return mapping if isinstance(key, ast.Constant) and key.value in _KEYS else None


def _scopes(node: ast.AST, prefix: str = "", in_session_class: bool = False):
    """``(qualified name, function node, inside WorkflowSession)`` for every function under *node*."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield prefix + child.name, child, in_session_class
            yield from _scopes(child, f"{prefix}{child.name}.", in_session_class)
        elif isinstance(child, ast.ClassDef):
            yield from _scopes(child, f"{prefix}{child.name}.", child.name == "WorkflowSession")
        else:
            yield from _scopes(child, prefix, in_session_class)


def _own_nodes(scope: ast.AST):
    """The nodes of *scope* itself, without those of a function or class defined inside it."""
    pending = list(ast.iter_child_nodes(scope))
    while pending:
        node = pending.pop(0)
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield node
            pending.extend(ast.iter_child_nodes(node))


def _reads(source: str, filename: str) -> set:
    """``"filename:function"`` for each function of *source* that reads identity from a session."""
    found: set = set()
    tree = parse_cache.parse(source)
    for name, scope, in_session_class in [("<module>", tree, False), *_scopes(tree)]:
        aliases: set = set()
        nodes = list(_own_nodes(scope))
        for node in nodes:  # first every alias, whatever its depth
            if isinstance(node, ast.Assign) and _is_session_metadata(node.value, aliases, in_session_class):
                if _read_of(node.value) is None:
                    aliases.update(target.id for target in node.targets if isinstance(target, ast.Name))
        for node in nodes:
            mapping = _read_of(node)
            called = isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "kb_principal"
            if called or (mapping is not None and _is_session_metadata(mapping, aliases, in_session_class)):
                found.add(f"{filename}:{name}")
    return found


@lru_cache(maxsize=1)
def _scan() -> tuple:
    paths = [path for path in _PACKAGE.rglob("*.py") if not is_test_filename(path.name, include_js=False)]
    found: set = set()
    for path in paths:
        found |= _reads(path.read_text(encoding="utf-8"), path.relative_to(_PACKAGE).as_posix())
    return len(paths), frozenset(found)


def test_no_turn_reads_identity_from_the_shared_session():
    scanned, found = _scan()

    assert scanned >= _FILE_FLOOR
    assert found - _EXCEPTIONS == set(), "read the turn's context instead: chat_workflow.turn_identity"
    assert _EXCEPTIONS - found == set(), "a recorded exception no longer reads the session: remove it"


def test_the_detector_sees_each_shape_of_read():
    planted = """
def direct(session):
    return session.metadata.get("user_id")

def subscript(self):
    return self.sessions["a"].metadata["company_id"]

def aliased(session):
    metadata = getattr(session, "metadata", None) or {}
    return metadata.get("org_id")

def principal(session):
    return session.kb_principal()

class WorkflowSession:
    def peek(self):
        return self.metadata["tenant_id"]
"""
    names = {entry.split(":")[1] for entry in _reads(planted, "x.py")}

    assert names == {"direct", "subscript", "aliased", "principal", "WorkflowSession.peek"}


def test_the_detector_leaves_writes_and_other_metadata_alone():
    clean = """
def write(session, context):
    session.metadata["user_id"] = context.get("user_id")

def message(msg, session):
    session.metadata.get("model_override")
    return msg.metadata.get("user_id")
"""
    assert _reads(clean, "x.py") == set()
