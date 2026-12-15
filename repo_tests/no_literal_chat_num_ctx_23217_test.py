# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No literal ``num_ctx`` or ``keep_alive`` in a request payload outside the chat-model helpers (#23217).

Every caller of the chat model sends ``autobot_shared.chat_model_context.chat_context_options`` (``num_ctx`` /
``num_gpu``) and ``chat_keep_alive_field`` (``keep_alive``); a caller that sends its own value makes Ollama rebuild
the resident runner on every alternation. Two overseer calls hardcoded ``"num_ctx": 4096`` and sent no
``keep_alive`` until #23217.

MATCHER: a dict literal with the key ``"num_ctx"`` bound to an int literal, or ``"keep_alive"`` bound to a str / int
literal (read from the syntax tree, so a comment or docstring is not a site). A value that is a name, attribute or
call (``ModelConfig.CHAT_NUM_CTX``, ``request.metadata.get(...)``) is the helper's own path and is not a site.

BOUNDARY: tracked non-test ``.py`` files. Exempt by design: ``autobot_shared/chat_model_context.py``, the helper
module. NOT seen: ``num_ctx=4096`` as a call keyword, ``payload["num_ctx"] = 4096`` assignments, and payloads built
by string. ALLOWLIST (exact, with the reason): ``autobot-backend/knowledge/base.py`` sends ``num_ctx`` to an
embedding/indexing client, not the chat model. A new site fails; an allowlisted one that left the tree fails too.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_HELPER = "autobot_shared/chat_model_context.py"
_ALLOWED = {"autobot-backend/knowledge/base.py": 1}  # embedding kwarg ``ollama_additional_kwargs``, not a chat call
_TEST_MARKERS = ("_test.py", "/tests/", "conftest.py")


def _is_literal(key: str, value: ast.expr) -> bool:
    if isinstance(value, ast.UnaryOp) and isinstance(value.op, (ast.USub, ast.UAdd)):
        value = value.operand  # ``-1`` is a unary minus over ``1`` in the syntax tree, not one constant
        if not (isinstance(value, ast.Constant) and isinstance(value.value, int)):
            return False  # ``-"x"`` is no literal; ``-True`` is caught as a bool below
    if not isinstance(value, ast.Constant) or isinstance(value.value, bool):
        return False
    return isinstance(value.value, int) if key == "num_ctx" else isinstance(value.value, (str, int))


def literal_sites(source: str) -> int:
    """How many dict literals bind ``num_ctx`` / ``keep_alive`` to a literal value."""
    count = 0
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if (
                    isinstance(key, ast.Constant)
                    and key.value in ("num_ctx", "keep_alive")
                    and _is_literal(key.value, value)
                ):
                    count += 1
    return count


def _population(root: Path) -> list[str]:
    try:
        paths = tracked_paths(root, "*.py")
    except EmptyEnumeration:  # a tree with no files is an empty population: the declared floor rejects it
        return []
    return [p for p in paths if p != _HELPER and not any(m in f"/{p}" for m in _TEST_MARKERS)]


REACH = declare(
    "no-literal-chat-num-ctx",
    discover=_population,
    what="non-test python source",
    floor=500,
    growth=5000,
)


def _live() -> dict[str, int]:
    root = repo_root()
    found: dict[str, int] = {}
    for rel in REACH.examined(root):
        try:
            n = literal_sites((root / rel).read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        if n:
            found[rel] = n
    return found


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('r = {"options": {"num_ctx": 4096}}', 1),
        ('r = {"keep_alive": "5m"}', 1),
        ('r = {"keep_alive": -1}', 1),
        ('r = {"num_ctx": -4096}', 1),
        ('r = {"keep_alive": +1}', 1),
        ('r = {"num_ctx": -True}', 0),
        ('r = {"keep_alive": -value}', 0),
        ('r = {"keep_alive": -"5m"}', 0),
        ('r = {"num_ctx": ModelConfig.CHAT_NUM_CTX}', 0),
        ('r = {"num_ctx": req.metadata.get("num_ctx", 1)}', 0),
        ('r = {"keep_alive": value}', 0),
        ('r = {"num_ctx": True}', 0),
        ('"""{"num_ctx": 4096}"""', 0),
        ('# {"num_ctx": 4096}\nr = {}', 0),
        ('r = {"num_predict": 512}', 0),
    ],
)
def test_the_matcher_reads_literal_payload_values_only(source, expected):
    assert literal_sites(source) == expected


def test_no_chat_payload_hardcodes_num_ctx_or_keep_alive_outside_the_helper():
    assert _live() == _ALLOWED, (
        "a literal num_ctx/keep_alive in a request payload: use chat_context_options / chat_keep_alive_field "
        "from autobot_shared.chat_model_context (#23217), or, for a non-chat call, justify it in _ALLOWED"
    )
