# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the single LLM response extractor (#20186)."""

import ast
from pathlib import Path

from agents.llm_response_content import extract_response_content

_AGENTS_DIR = Path(__file__).parent
_HOME = "llm_response_content.py"
_EXTRACTOR_NAMES = {
    "_extract_response_content",
    "extract_response_content",
    "_try_extract_from_message",
    "_try_extract_from_choices",
    "try_extract_message_content",
    "try_extract_choices_content",
}


def _function_bodies_walking_choices(tree: ast.AST):
    """Yield functions that index ``choices`` and read ``message``/``content`` themselves."""
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        consts = {
            n.value
            for n in ast.walk(node)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
        }
        if {"choices", "message", "content"} <= consts:
            yield node


def _duplicate_extractors(source: str, name: str = "<src>") -> list:
    """Return ``name:func`` for each duplicate extractor body in ``source``."""
    tree = ast.parse(source)
    return [f"{name}:{node.name}" for node in _function_bodies_walking_choices(tree)]


def test_scan_flags_synthetic_duplicate_extractor():
    dup = (
        "def pull(r):\n"
        "    return r['choices'][0]['message']['content']\n"
    )
    clean = "def pull(r):\n    return r['text']\n"
    assert _duplicate_extractors(dup) == ["<src>:pull"]
    assert _duplicate_extractors(clean) == []


def test_extractor_has_one_home_under_agents():
    offenders = []
    for path in _AGENTS_DIR.rglob("*.py"):
        if path.name == _HOME or path.name.endswith("_test.py"):
            continue
        offenders += _duplicate_extractors(path.read_text(encoding="utf-8"), path.name)
    assert offenders == [], f"second LLM response extractor body outside {_HOME}: {offenders}"


def test_extractor_named_copies_only_delegate():
    for path in _AGENTS_DIR.rglob("*.py"):
        if path.name == _HOME or path.name.endswith("_test.py"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name in _EXTRACTOR_NAMES:
                called = {
                    c.func.id
                    for c in ast.walk(node)
                    if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
                }
                assert "extract_response_content" in called, (
                    f"{path.name}:{node.name} does not delegate"
                )


def test_error_text_is_caller_supplied():
    class Boom:
        @property
        def content(self):
            raise RuntimeError("x")

    assert extract_response_content(Boom(), error_text="custom") == "custom"
    assert extract_response_content(Boom()) == "Error processing response"
