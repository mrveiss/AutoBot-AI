# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Chat ``temperature`` / ``top_p`` have one home: ``ModelConfig`` in ``autobot_shared/ssot_constants.py`` (#23428).

The GUI chat payload (``chat_workflow/prompt_window.py::chat_request_options``) and the ``LLMService`` CHAT task
default (``services/llm_task_defaults.py::task_type_defaults``) each wrote ``0.7`` / ``0.9`` as literals, and
``LLMDefaults.DEFAULT_TOP_P`` repeated ``0.9`` beside ``ModelConfig.DEFAULT_TOP_P``. A change to one left the others
behind. The defaults are written once, in ``ssot_llm_sampling``, and ``ModelConfig`` re-exports them; the two chat
paths read the env-backed ``config.llm_temperature`` / ``config.llm_top_p`` (``chat_workflow/
chat_sampling_single_home_23428_test.py`` proves they send the same values).

MATCHER: inside each named site, a ``"temperature"`` or ``"top_p"`` dict key (or a ``DEFAULT_TOP_P`` /
``DEFAULT_TEMPERATURE`` class attribute) whose value is a numeric literal.

BOUNDARY: only the three chat sampling sites below. NOT seen: other task types' temperatures in
``TASK_TYPE_DEFAULTS`` (each is its own tuning, not the chat default), and sampling values outside these files.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

from tools.lint._parse_cache import parse

_KEYS = {"temperature", "top_p"}
_ATTRS = {"DEFAULT_TEMPERATURE", "DEFAULT_TOP_P"}
# (file, enclosing def or class; TASK_TYPE_DEFAULTS means its CHAT entry only)
_SITES = (
    ("autobot-backend/chat_workflow/prompt_window.py", "chat_request_options"),
    ("autobot-backend/services/llm_task_defaults.py", "TASK_TYPE_DEFAULTS"),
    ("autobot_shared/ssot_constants.py", "LLMDefaults"),
)


def _is_number(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and type(node.value) in (int, float)


def _dict_literals(node: ast.AST) -> list[str]:
    hits = []
    for sub in ast.walk(node):
        if isinstance(sub, ast.Dict):
            for key, value in zip(sub.keys, sub.values):
                if isinstance(key, ast.Constant) and key.value in _KEYS and _is_number(value):
                    hits.append(f"{key.value}={value.value}")
        elif isinstance(sub, ast.Assign) and _is_number(sub.value):
            hits += [f"{t.id}={sub.value.value}" for t in sub.targets if isinstance(t, ast.Name) and t.id in _ATTRS]
    return hits


def _chat_entry(tree: ast.AST) -> ast.AST | None:
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Attribute) and key.attr == "value" and getattr(key.value, "attr", "") == "CHAT":
                    return value
    return None


def _site(tree: ast.AST, name: str) -> ast.AST | None:
    if name == "TASK_TYPE_DEFAULTS":
        return _chat_entry(tree)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name == name:
            return node
    return None


def literals_in(source: str, name: str) -> list[str]:
    node = _site(parse(source), name)  # memoised and read-only (#20814)
    assert node is not None, f"site {name} not found: the guard would pass vacuously"
    return _dict_literals(node)


@pytest.mark.parametrize("rel, name", _SITES)
def test_chat_sampling_reads_the_one_home(rel: str, name: str) -> None:
    source = (Path(repo_root()) / rel).read_text(encoding="utf-8")
    assert literals_in(source, name) == [], f"{rel}::{name} hard-codes chat sampling; use ModelConfig (#23428)"


def test_matcher_flags_a_literal_and_passes_the_home() -> None:
    bad = 'def chat_request_options(m):\n    return {"temperature": 0.7, "top_p": 0.9}\n'
    good = 'def chat_request_options(m):\n    return {"temperature": ModelConfig.DEFAULT_TEMPERATURE}\n'
    chat_bad = 'TASK_TYPE_DEFAULTS = {LLMType.CHAT.value: {"temperature": 0.7}, X.RAG.value: {"temperature": 0.2}}'
    chat_ok = 'TASK_TYPE_DEFAULTS = {LLMType.CHAT.value: {"max_tokens": 1}, X.RAG.value: {"temperature": 0.2}}'
    assert literals_in(bad, "chat_request_options") == ["temperature=0.7", "top_p=0.9"]
    assert literals_in(good, "chat_request_options") == []
    assert literals_in(chat_bad, "TASK_TYPE_DEFAULTS") == ["temperature=0.7"]
    assert literals_in(chat_ok, "TASK_TYPE_DEFAULTS") == []
    assert literals_in("class LLMDefaults:\n    DEFAULT_TOP_P = 0.9\n", "LLMDefaults") == ["DEFAULT_TOP_P=0.9"]
