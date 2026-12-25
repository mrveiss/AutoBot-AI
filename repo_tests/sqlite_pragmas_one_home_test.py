# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every production SQLite connection takes the canonical pragmas or records why not (#23400).

``autobot_shared/sqlite_connection.py`` owns the pragma set. In non-test Python, a ``sqlite3.connect``,
``sqlite3.Connection(...)`` or ``aiosqlite.connect`` passes only when one of these holds:

* it is in the home file;
* the connection it is bound to is handed to ``apply_sqlite_pragmas`` / ``apply_sqlite_pragmas_async`` later in
  the same function, before the name is bound again (bindings are read in source order, not by branch);
* a comment on the call, or directly above it, reads ``# sqlite-defaults: <reason>`` with a non-empty reason.

``connect_sqlite`` in the home is the opener for the common case. The tolerance is ZERO and there is no file
allowlist: the reason sits beside the call it excuses. A reference that is not a call
(``to_thread(sqlite3.connect, path)``) has no connection to apply anything to, so it needs the marker.

This reads Python syntax, so it does NOT see: a connect inside a string (the SLM's remote snapshot script), in
shell, Ansible or another language; a SQLite engine built through SQLAlchemy; the module reached by
``getattr`` / ``importlib`` or rebound to another name (``db = sqlite3``). It does not check that the marker's
reason is true, or that an apply call behind a condition always runs.
"""

from __future__ import annotations

import ast
import io
import re
import tokenize

from repo_tests._paths import repo_root
from repo_tests._reach import declare

from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

HOME = "autobot_shared/sqlite_connection.py"
_DRIVERS = ("sqlite3", "aiosqlite")
_HELPERS = ("apply_sqlite_pragmas", "apply_sqlite_pragmas_async")
_MARKER = re.compile(r"#\s*sqlite-defaults:\s*\S")
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def _is_test_path(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    if name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py":
        return True
    return "/tests/" in f"/{rel}" or rel.startswith("repo_tests/")


def _aliases(tree: ast.Module) -> dict[str, str]:
    """Local name -> dotted origin, for every import of a driver, the home module or a helper."""
    found: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                local = item.asname or item.name.split(".")[0]
                found[local] = item.name if item.asname else local
        elif isinstance(node, ast.ImportFrom) and node.module:
            for item in node.names:
                found[item.asname or item.name] = f"{node.module}.{item.name}"
    return found


def _origin(node: ast.AST, aliases: dict[str, str]) -> str:
    """The dotted origin of a ``Name`` / ``Attribute`` chain that starts at an import, else ``""``."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name) or node.id not in aliases:
        return ""
    return ".".join([aliases[node.id], *reversed(parts)])


def _opens(node: ast.AST, aliases: dict[str, str], called: set[int]) -> bool:
    """Whether *node* names a driver's opener (``Connection`` only when called: otherwise it is an annotation)."""
    origin = _origin(node, aliases)
    if not origin or origin.split(".")[0] not in _DRIVERS:
        return False
    last = origin.rsplit(".", 1)[-1]
    return last == "connect" or (last == "Connection" and id(node) in called)


def _scope_nodes(scope: ast.AST):
    """The nodes of one function (or the module body), not of the functions nested in it."""
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, _FUNCTIONS):
            stack.extend(ast.iter_child_nodes(node))


def _bound_name(node: ast.AST) -> tuple[ast.expr | None, ast.expr | None]:
    """``(target, value)`` when *node* binds a value to one name, else ``(None, None)``."""
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        return node.targets[0], node.value
    if isinstance(node, ast.AnnAssign):
        return node.target, node.value
    if isinstance(node, ast.withitem):
        return node.optional_vars, node.context_expr
    return None, None


def _position(node: ast.AST) -> tuple[int, int]:
    return node.lineno, node.col_offset


def _bindings_and_applies(scope: ast.AST, aliases: dict[str, str]) -> tuple[list, list]:
    """``(name, value)`` for each single-name binding in *scope*, and ``(name, apply call)`` for each helper call."""
    bound: list[tuple[str, ast.expr]] = []
    applied: list[tuple[str, ast.Call]] = []
    for node in _scope_nodes(scope):
        target, value = _bound_name(node)
        value = value.value if isinstance(value, ast.Await) else value
        if target is not None and value is not None:
            bound.append((ast.unparse(target), value))
        if isinstance(node, ast.Call) and node.args:
            module, _, name = _origin(node.func, aliases).rpartition(".")
            if module == "autobot_shared.sqlite_connection" and name in _HELPERS:
                applied.append((ast.unparse(node.args[0]), node))
    return bound, applied


def _applied_calls(scope: ast.AST, aliases: dict[str, str]) -> set[int]:
    """``id()`` of each value in *scope* a canonical helper receives: the NEAREST binding before the apply only."""
    bound, applied = _bindings_and_applies(scope, aliases)
    credited: set[int] = set()
    for name, apply in applied:
        earlier = [value for seen, value in bound if seen == name and _position(value) <= _position(apply)]
        if earlier:
            credited.add(id(max(earlier, key=_position)))
    return credited


def _comments(text: str) -> dict[int, tuple[str, bool]]:
    """Line -> (comment, whether the comment is all the line holds). Strings are not comments."""
    found: dict[int, tuple[str, bool]] = {}
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type == tokenize.COMMENT:
            found[token.start[0]] = (token.string, token.line.strip().startswith("#"))
    return found


def _marked(node: ast.expr, comments: dict[int, tuple[str, bool]]) -> bool:
    """A marker on any line of *node*, or in the comment block ending on the line above it."""
    lines = list(range(node.lineno, node.end_lineno + 1))
    above = node.lineno - 1
    while comments.get(above, ("", False))[1]:
        lines.append(above)
        above -= 1
    return any(_MARKER.search(comments.get(line, ("", False))[0]) for line in lines)


def bare_connects(text: str) -> list[int]:
    """Line numbers in *text* that open SQLite with neither the canonical pragmas nor a recorded reason."""
    tree = ast.parse(text)
    aliases = _aliases(tree)
    calls = {id(node.func): node for node in ast.walk(tree) if isinstance(node, ast.Call)}
    openers = [node for node in ast.walk(tree) if _opens(node, aliases, set(calls))]
    if not openers:
        return []
    scopes = [tree, *(node for node in ast.walk(tree) if isinstance(node, _FUNCTIONS))]
    applied = set().union(*(_applied_calls(scope, aliases) for scope in scopes))
    comments = _comments(text)
    found = []
    for opener in openers:
        call = calls.get(id(opener))
        if (call is not None and id(call) in applied) or _marked(call or opener, comments):
            continue
        found.append(opener.lineno)
    return sorted(found)


def _discover(root) -> list[str]:
    """Tracked non-test ``.py`` files; an empty tree -> ``[]``."""
    try:
        found = tracked_paths(root, "*.py")
    except EmptyEnumeration:
        return []
    return [p for p in found if not _is_test_path(p)]


#: Tracked non-test .py files (4717 measured at the base). New declaration: pins ``floor=`` until it lands (#19676).
REACH = declare(
    "sqlite-pragmas-one-home-23400",
    discover=_discover,
    what="tracked non-test python files",
    floor=4500,
    growth=800,
)


def test_every_production_connection_takes_the_pragmas_or_says_why_not() -> None:
    root = repo_root()
    files = REACH.examined(root)
    stray: list[str] = []
    for rel in files:
        if rel == HOME:
            continue
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        if "sqlite" in text:
            stray.extend(f"{rel}:{line}" for line in bare_connects(text))
    REACH.completed(files, root)
    assert not stray, (
        "use autobot_shared.sqlite_connection.connect_sqlite (or apply_sqlite_pragmas), or say why the database "
        "stays on SQLite defaults with `# sqlite-defaults: <reason>` (#23400):\n  " + "\n  ".join(sorted(stray))
    )


def test_the_matcher_sees_the_home_so_an_empty_sweep_cannot_pass() -> None:
    """The home opens SQLite itself, in ``connect_sqlite``: a matcher that drifted would find nothing there."""
    text = (repo_root() / HOME).read_text(encoding="utf-8")
    tree = ast.parse(text)
    assert any(_opens(node, _aliases(tree), set()) for node in ast.walk(tree))


_APPLY = "from autobot_shared.sqlite_connection import apply_sqlite_pragmas\n"


def test_a_bare_connection_is_flagged_however_it_is_spelled() -> None:
    flagged = (
        "import sqlite3\nsqlite3.connect('a.db')\n",
        "import sqlite3 as db\ndb.connect('a.db')\n",
        "from sqlite3 import connect as opener\nopener('a.db')\n",
        "import aiosqlite\nasync def f():\n    async with aiosqlite.connect('a.db') as c:\n        pass\n",
        "import sqlite3\nsqlite3.Connection('a.db')\n",
        "import sqlite3\nrun(sqlite3.connect, 'a.db')\n",
        "import sqlite3\nconn = sqlite3.connect(\n    'a.db'\n)\n",
        # applied to another connection, in another function, or by a local function of the same name
        # the name is bound again before the apply: only the second connection receives the pragmas
        _APPLY + "import sqlite3\ndef f():\n    c = sqlite3.connect('a')\n    c = sqlite3.connect('b')\n"
        "    apply_sqlite_pragmas(c)\n",
        _APPLY + "import sqlite3\ndef f(other):\n    c = sqlite3.connect('a.db')\n    apply_sqlite_pragmas(other)\n",
        _APPLY + "import sqlite3\ndef f():\n    c = sqlite3.connect('a.db')\ndef g(c):\n    apply_sqlite_pragmas(c)\n",
        "import sqlite3\ndef f():\n    c = sqlite3.connect('a.db')\n    apply_sqlite_pragmas(c)\n",
    )
    for text in flagged:
        assert len(bare_connects(text)) == 1, text


def test_the_helper_on_the_same_connection_passes() -> None:
    clean = (
        _APPLY + "import sqlite3\ndef f():\n    c = sqlite3.connect('a.db')\n    apply_sqlite_pragmas(c)\n",
        _APPLY + "import sqlite3\ndef f():\n    with sqlite3.connect('a.db') as c:\n        apply_sqlite_pragmas(c)\n",
        "from autobot_shared import sqlite_connection as home\nimport aiosqlite\n"
        "async def f(self):\n    self.c = await aiosqlite.connect('a.db')\n"
        "    await home.apply_sqlite_pragmas_async(self.c)\n",
        "from autobot_shared.sqlite_connection import connect_sqlite\nconnect_sqlite('a.db')\n",
        "import sqlite3\ndef f(c: sqlite3.Connection) -> sqlite3.Connection:\n    return c\n",
    )
    for text in clean:
        assert bare_connects(text) == [], text


def test_a_marker_needs_a_reason_and_must_sit_on_or_above_the_call() -> None:
    head = "import sqlite3\n"
    for text in (
        head + "sqlite3.connect('a.db')  # sqlite-defaults: the caller's database\n",
        head + "# sqlite-defaults: the caller's database\n# read once\nsqlite3.connect('a.db')\n",
        head + "c = sqlite3.connect(\n    'a.db'\n)  # sqlite-defaults: the caller's database\n",
    ):
        assert bare_connects(text) == [], text
    for text in (
        head + "sqlite3.connect('a.db')  # sqlite-defaults:\n",
        head + "sqlite3.connect('a.db')  # the caller's database\n",
        head + "# sqlite-defaults: too far away\n\nsqlite3.connect('a.db')\n",
        head + "x = 1  # sqlite-defaults: another line's\nsqlite3.connect('a.db')\n",
        head + "sqlite3.connect('# sqlite-defaults: inside a string')\n",
    ):
        assert len(bare_connects(text)) == 1, text
