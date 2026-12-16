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

BOUNDARY: tracked non-test ``.py`` files under ``_ROOTS`` (a test module is one
``autobot_shared.testfile_names.is_test_filename`` names, or any file under a ``tests`` directory). A discovered file
the scanner cannot parse fails the guard, so the scan is complete or red. Exempt by design:
``autobot_shared/chat_model_context.py``, the helper module. NOT seen: ``num_ctx=4096`` as a call keyword,
``payload["num_ctx"] = 4096`` assignments, and payloads built by string. ALLOWLIST (exact, with the reason): ``autobot-backend/knowledge/base.py`` sends
``num_ctx`` to an embedding/indexing client, not the chat model. A new site fails; an allowlisted one that left the tree fails too.
"""

from __future__ import annotations

import ast
from pathlib import Path, PurePosixPath

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.testfile_names import is_test_filename
from tools.lint._parse_cache import parse
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_HELPER = "autobot_shared/chat_model_context.py"
#: The components that can build a chat request (a literal ``"num_ctx"`` / ``"keep_alive"`` elsewhere is a docs
#: example or a script, and none exists today). A new top-level component that talks to the chat model is added here.
_ROOTS = (
    "autobot-backend/",
    "autobot_shared/",
    "autobot-slm-backend/",
    "autobot-npu-worker/",
    "autobot-infrastructure/",
)
_ALLOWED = {"autobot-backend/knowledge/base.py": 1}  # embedding kwarg ``ollama_additional_kwargs``, not a chat call
_UNPARSEABLE = (SyntaxError, ValueError)  # ValueError covers UnicodeDecodeError and a source with a null byte


def _is_test_source(path: str) -> bool:
    """A test module by the repo's one name rule (``is_test_filename``, as ``pytest.ini`` collects) or under ``tests``."""
    return is_test_filename(path, include_js=False) or "tests" in PurePosixPath(path).parts[:-1]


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
    for node in ast.walk(parse(source)):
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
    return [p for p in paths if p.startswith(_ROOTS) and p != _HELPER and not _is_test_source(p)]


REACH = declare(
    "no-literal-chat-num-ctx",
    discover=_population,
    what="non-test python source",
    roots=_ROOTS,
    floor=4135,  # the live population is 4285: pinned mid-window (``FloorWindow.window``), explicit until base has it
    growth=300,
)


def _scan(root: Path, rels) -> tuple[dict[str, int], dict[str, str]]:
    """``(sites by file, error type by file)`` over *rels*; a file that cannot be parsed is reported, not skipped."""
    found: dict[str, int] = {}
    failed: dict[str, str] = {}
    for rel in rels:
        try:
            n = literal_sites((root / rel).read_text(encoding="utf-8"))
        except _UNPARSEABLE as exc:
            failed[rel] = type(exc).__name__
            continue
        if n:
            found[rel] = n
    return found, failed


def _live() -> tuple[dict[str, int], dict[str, str]]:
    root = repo_root()
    rels = REACH.examined(root)
    found, failed = _scan(root, rels)
    REACH.completed(len(rels) - len(failed), root)  # the floor bounds what was parsed, not what was listed
    return found, failed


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
    found, failed = _live()
    assert failed == {}, f"discovered files the scan could not parse, so it did not cover the tree: {failed}"
    assert found == _ALLOWED, (
        "a literal num_ctx/keep_alive in a request payload: use chat_context_options / chat_keep_alive_field "
        "from autobot_shared.chat_model_context (#23217), or, for a non-chat call, justify it in _ALLOWED"
    )


def test_a_file_the_scanner_cannot_parse_is_reported_not_skipped(tmp_path):
    (tmp_path / "ok.py").write_text('r = {"num_ctx": 4096}\n', encoding="utf-8")
    (tmp_path / "broken.py").write_text("def (:\n", encoding="utf-8")
    (tmp_path / "binary.py").write_bytes(b"x = '\xff'\n")

    found, failed = _scan(tmp_path, ["ok.py", "broken.py", "binary.py"])

    assert found == {"ok.py": 1}
    assert failed == {"broken.py": "SyntaxError", "binary.py": "UnicodeDecodeError"}


@pytest.mark.parametrize(
    ("path", "is_test"),
    [
        ("autobot-backend/test_chat.py", True),
        ("autobot-backend/chat_test.py", True),
        ("autobot-backend/conftest.py", True),
        ("autobot-backend/tests/helpers.py", True),
        ("autobot-backend/api/chat.py", False),
        ("autobot-backend/tests_support/chat.py", False),  # a name that merely contains ``tests``
        ("autobot-backend/latest_test_helper.py", False),  # contains ``_test`` but is neither prefix nor suffix
        ("autobot-backend/tests.py", True),
        ("autobot-backend/foo_test.py/real.py", False),  # a directory named like a test file
    ],
)
def test_a_test_source_is_recognised_by_name_not_by_substring(path, is_test):
    assert _is_test_source(path) is is_test
