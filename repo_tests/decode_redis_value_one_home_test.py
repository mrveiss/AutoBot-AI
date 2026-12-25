# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Bytes-to-str decoding of a Redis reply has ONE home: ``decode_redis_value`` (#22825).

``autobot_shared/redis_utils.py`` owns ``decode_redis_value``: ``None`` stays ``None``, ``bytes`` are decoded
as UTF-8, anything else passes through. A private copy can drift from it. Where a caller needs ``str``, it
composes the home: ``str(decode_redis_value(x))``.

A copy is a type test on a value plus a strict UTF-8 decode of that same value, in any spelling:

* a ternary, either way round (``isinstance(x, bytes)`` or ``isinstance(x, str) else x.decode()``);
* an ``if`` statement that holds the decode, in either branch, with or without ``return`` or ``try``;
* an ``if`` that leaves early (``return``, ``continue``, ``raise``, ``break``), followed by the decode;
* the test may be ``isinstance``, ``type(x) is bytes`` or ``hasattr(x, "decode")``, and ``x`` may be any
  expression, a call included (``isinstance(d.get("k"), bytes)``).

A lossy ``errors=...`` decode or another encoding is a different contract and is never matched.

Two things are allowed outside the home. A value that is NOT a Redis reply (an HTTP body, a database
column) records that beside the code: ``# not-a-redis-reply: <reason>`` on the flagged line or the one above.
A file held by an open PR is listed in ``PENDING_COPIES`` with its exact count, so the entry fails once the
copy is gone.

Blind spots: a decode with no type test around it, a test and decode on differently written expressions
(``v = d[k]`` tested as ``d[k]``), a test inside ``and``/``or`` or a comprehension filter alone, a test held
in a variable (``flag = isinstance(x, bytes)``), ``match`` statements, ``codecs.decode``, ``bytes.decode(x)`` and
``map(bytes.decode, xs)``, an encoding written ``"utf_8"`` or held in a constant, and ``str(x, "utf-8")`` split
over lines in a file with no ``.decode(`` (the prefilter skips it).
"""

from __future__ import annotations

import ast
import re

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

HOME = "autobot_shared/redis_utils.py"

#: Copies in files an open PR holds: path -> (copies, why). Convert and delete the entry once the PR lands.
PENDING_COPIES = {
    "autobot-backend/desktop_streaming_manager.py": (1, "held by open PR #23801"),
    "autobot-backend/knowledge/base.py": (1, "held by open PR #23801"),
    "autobot-backend/services/npu_worker_manager.py": (1, "held by open PR #23819"),
}

_NOT_A_REPLY = re.compile(r"#\s*not-a-redis-reply:\s*\S")
_TESTED_TYPES = {"bytes", "bytearray", "str"}
#: Cheap prefilter, so only files that can hold a decode call are parsed.
_MAY_DECODE = re.compile(r"\.decode\(|\bstr\(.*utf", re.IGNORECASE)


def _type_tested_values(test: ast.expr) -> set[str]:
    """Dumps of every expression whose bytes/str type *test* asks about."""
    found = set()
    for node in ast.walk(test):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and len(node.args) == 2:
            names = {n.id for n in ast.walk(node.args[1]) if isinstance(n, ast.Name)}
            asks_type = node.func.id == "isinstance" and names & _TESTED_TYPES
            asks_attr = node.func.id == "hasattr" and getattr(node.args[1], "value", None) == "decode"
            if asks_type or asks_attr:
                found.add(ast.dump(node.args[0]))
        elif isinstance(node, ast.Compare) and isinstance(node.left, ast.Call):
            call = node.left
            if getattr(call.func, "id", None) == "type" and len(call.args) == 1:
                if {getattr(c, "id", None) for c in node.comparators} & _TESTED_TYPES:
                    found.add(ast.dump(call.args[0]))
    return found


def _strict_utf8_subject(node: ast.AST) -> str | None:
    """The dump of the value *node* decodes as strict UTF-8, else ``None``."""
    if not isinstance(node, ast.Call):
        return None
    if isinstance(node.func, ast.Attribute) and node.func.attr == "decode":
        subject, args = node.func.value, node.args
    elif getattr(node.func, "id", None) == "str" and len(node.args) + len(node.keywords) > 1 and node.args:
        subject, args = node.args[0], node.args[1:]
    else:
        return None
    options = {k.arg: k.value for k in node.keywords}
    options.update(zip(("encoding", "errors"), args))
    encoding = getattr(options.get("encoding"), "value", "utf-8" if "encoding" not in options else "")
    errors = getattr(options.get("errors"), "value", "strict" if "errors" not in options else "")
    strict = str(encoding).lower() in ("utf-8", "utf8") and errors == "strict"
    return ast.dump(subject) if strict else None


def _decodes_of(nodes: list, values: set[str]) -> set[ast.AST]:
    if not values:
        return set()
    return {d for root in nodes for d in ast.walk(root) if _strict_utf8_subject(d) in values}


def _copies_in_block(statements: list) -> list[tuple[int, set[ast.AST]]]:
    """``if`` that leaves early, then the decode among the statements after it."""
    found = []
    for index, stmt in enumerate(statements):
        if isinstance(stmt, ast.If) and isinstance(stmt.body[-1], (ast.Return, ast.Continue, ast.Raise, ast.Break)):
            found.append((stmt.lineno, _decodes_of(statements[index + 1 :], _type_tested_values(stmt.test))))
    return found


def _copies_at(node: ast.AST) -> list[tuple[int, set[ast.AST]]]:
    """``(line of the type test, decode calls)`` for every copy that starts at *node*."""
    found = []
    if isinstance(node, (ast.If, ast.IfExp)):
        branches = [node.body, node.orelse] if isinstance(node, ast.IfExp) else [*node.body, *node.orelse]
        found.append((node.lineno, _decodes_of(branches, _type_tested_values(node.test))))
    for _, value in ast.iter_fields(node):
        if isinstance(value, list) and value and isinstance(value[0], ast.stmt):
            found.extend(_copies_in_block(value))
    return found


def copy_sites(source: str) -> list[tuple[int, int]]:
    """``(line of the decode, line of its type test)`` per copy that has no recorded reason."""
    if not _MAY_DECODE.search(source):
        return []
    lines = source.splitlines()
    copies: dict[ast.AST, int] = {}
    excused: set[ast.AST] = set()
    for node in ast.walk(parse_cache.parse(source)):
        for line, decodes in _copies_at(node):
            recorded = any(_NOT_A_REPLY.search(text) for text in lines[max(line - 2, 0) : line])
            if recorded:
                excused.update(decodes)
                continue
            for decode in decodes:
                copies.setdefault(decode, line)
    return sorted((decode.lineno, line) for decode, line in copies.items() if decode not in excused)


def _describe(rel: str, sites: list[tuple[int, int]], pending: int) -> str:
    """One file's mismatch, with ``file:line`` for each copy and where a reason marker would count."""
    where = "".join(f"\n    {rel}:{line} (a marker counts on line {test} or {test - 1})" for line, test in sites)
    return f"{rel}: {len(sites)} copies, {pending} pending{where}"


def _discover(root) -> list[str]:
    """Tracked ``.py`` files; empty tree -> ``[]``."""
    try:
        return list(tracked_paths(root, "*.py"))
    except EmptyEnumeration:
        return []


#: Tracked .py files (9839 measured at the base). New declaration: pins ``floor=`` until it lands (#19676).
REACH = declare(
    "decode-redis-value-one-home",
    discover=_discover,
    what="tracked python files",
    floor=9090,
    growth=1500,
)


def test_no_inline_copy_outside_the_home() -> None:
    root = repo_root()
    files = REACH.examined(root)
    found = {}
    for rel in files:
        sites = copy_sites((root / rel).read_text(encoding="utf-8", errors="replace")) if rel != HOME else []
        if sites:
            found[rel] = sites
    REACH.completed(files, root)
    expected = {rel: count for rel, (count, _why) in PENDING_COPIES.items()}
    wrong = [
        _describe(rel, found.get(rel, []), expected.get(rel, 0))
        for rel in sorted(found.keys() | expected.keys())
        if len(found.get(rel, [])) != expected.get(rel, 0)
    ]
    assert not wrong, (
        "use autobot_shared.redis_utils.decode_redis_value (#22825), or drop a stale PENDING_COPIES entry:\n  "
        + "\n  ".join(wrong)
    )


def test_the_matcher_sees_the_home_so_an_empty_sweep_cannot_pass() -> None:
    """Population floor on the matcher itself: the home spells it once, so a drifted matcher finds none."""
    assert len(copy_sites((repo_root() / HOME).read_text(encoding="utf-8"))) == 1


@pytest.mark.parametrize(
    "source",
    [
        'x = v.decode("utf-8") if isinstance(v, bytes) else v',
        "x = v.decode() if isinstance(v, bytes) else v",
        "x = v.decode('UTF8') if isinstance(v, (bytes, bytearray)) else str(v)",
        "x = v if isinstance(v, str) else v.decode()",
        'x = str(v, "utf-8") if isinstance(v, bytes) else v',
        'x = d.get("k").decode() if isinstance(d.get("k"), bytes) else d.get("k")',
        "y = (b.decode()\n     if isinstance(b, bytes)\n     else b)",
        "if isinstance(v, bytes):\n    v = v.decode(encoding='utf-8')",
        "def f(v):\n    if isinstance(v, bytes):\n        return v.decode()\n    return v",
        "def f(v):\n    if isinstance(v, str):\n        return v\n    return v.decode()",
        "for v in vs:\n    if not isinstance(v, bytes):\n        continue\n    out.append(v.decode())",
        "if isinstance(v, bytes):\n    try:\n        v = v.decode()\n    except ValueError:\n        pass",
        "if isinstance(v, int):\n    pass\nelif isinstance(v, bytes):\n    out = v.decode()",
        "if type(v) is bytes:\n    v = v.decode()",
        'if hasattr(v, "decode"):\n    v = v.decode()',
        "if isinstance(row[0], bytes):\n    name = row[0].decode()",
        "def f(v):\n    if isinstance(v, str):\n        raise ValueError(v)\n    return v.decode()",
        "for v in vs:\n    if isinstance(v, str):\n        break\n    out.append(v.decode())",
    ],
)
def test_matcher_flags_every_spelling(source: str) -> None:
    assert len(copy_sites(source)) == 1, source


@pytest.mark.parametrize(
    "source",
    [
        "x = decode_redis_value(v)\ny = w.decode()",
        "x = str(decode_redis_value(v))\ny = w.decode()",
        "x = v.decode()",
        'x = v.decode("latin-1") if isinstance(v, bytes) else v',
        'x = v.decode("utf-8", errors="replace") if isinstance(v, bytes) else v',
        'x = v.decode("utf-8", "replace") if isinstance(v, bytes) else v',
        "x = v if isinstance(v, bytes) else None\ny = w.decode()",
        "x = w.decode() if isinstance(v, bytes) else w",
        "assert isinstance(v, bytes)\ntext = v.decode()",
        "# not-a-redis-reply: an HTTP body chunk\nx = v.decode() if isinstance(v, bytes) else v",
        "x = v.decode() if isinstance(v, bytes) else v  # not-a-redis-reply: subprocess output",
    ],
)
def test_matcher_ignores_what_is_not_a_copy(source: str) -> None:
    assert _MAY_DECODE.search(source), "the prefilter skips this control, so it cannot fail"
    assert copy_sites(source) == [], source


def test_a_copy_is_reported_at_its_decode_and_at_the_line_a_marker_counts_on() -> None:
    source = "import x\nif isinstance(v, bytes):\n    log()\n    v = v.decode()"
    assert copy_sites(source) == [(4, 2)]
    assert "a.py:4 (a marker counts on line 2 or 1)" in _describe("a.py", copy_sites(source), 0)


@pytest.mark.parametrize("marker", ["# not-a-redis-reply:", "# not a redis reply: typo"])
def test_a_marker_without_a_reason_excuses_nothing(marker: str) -> None:
    assert len(copy_sites(f"{marker}\nx = v.decode() if isinstance(v, bytes) else v")) == 1
