# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Only ``llm_shared/providers/ollama.py`` builds an Ollama ``/api/chat`` request (#23416).

``OllamaProvider.stream_completion`` once built its own ``/api/chat`` payload (model, messages, stream,
temperature, num_predict) beside ``OllamaRequestExecutor.build_request_data``: a streamed turn dropped ``num_ctx``,
``think``, ``keep_alive`` and ``num_gpu``, reloaded the resident model, and ignored the chunk caps. ``LocalLLM`` had a
third. Every chat payload now comes from ``build_request_data`` (``chat_completion``, ``stream_text``, ``LocalLLM``).

MATCHER: a non-test module that reaches the ``/api/chat`` URL, read from the syntax tree: a name, attribute or import
of ``ollama_chat_url``, or an ``ollama_api_url(base, "chat")`` call. A payload needs a URL to be posted to, and a
hand-built URL string is already refused by ``ollama_urls_single_builder_21856_test.py``, so the only way to POST a
chat request is through one of these. Prose (a comment or docstring) is not a site.

ALLOWLIST (exact site counts, with the reason): ``llm_shared/mock_providers.py`` POSTs the body ``build_request_data``
made (``LocalLLM._chat_payload``) to the chat URL itself, with its own timeout and OpenAI-shaped reply; it builds no
payload. A new site fails; an allowlisted file whose count changed fails too, so the list only shrinks.

BOUNDARY: tracked ``.py`` under ``_ROOTS``, tests skipped (they assert the wire URL on purpose). The builder module and
``autobot_shared/ollama_urls.py`` (where the URL helper is defined) are exempt. NOT seen: a hand-built ``/api/chat``
URL (the #21856 guard's job), the ``/api/generate`` payloads of the chat-template paths, and a payload posted by a
non-Python client.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.testfile_names import is_test_filename
from tools.lint._parse_cache import parse
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOTS = ("autobot-backend", "autobot-slm-backend", "autobot_shared", "autobot-infrastructure", "autobot-npu-worker")
_BUILDER = "autobot-backend/llm_shared/providers/ollama.py"
_URL_HOME = "autobot_shared/ollama_urls.py"
_SKIP_PARTS = {"node_modules", "tests", "__pycache__", ".venv", "venv"}
_ALLOWED = {"autobot-backend/llm_shared/mock_providers.py": 2}  # the import and the one call
_CHAT_URL_HELPER = "ollama_chat_url"
_PATH_HELPER = "ollama_api_url"


def _is_scanned(rel: str) -> bool:
    parts = set(rel.split("/"))
    return not (_SKIP_PARTS & parts or is_test_filename(rel) or rel in (_BUILDER, _URL_HOME))


def _name_of(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else None


def _is_chat_path_call(node: ast.AST) -> bool:
    """``ollama_api_url(base, "chat")`` with the path positional or by keyword."""
    if not (isinstance(node, ast.Call) and _name_of(node.func) == _PATH_HELPER):
        return False
    paths = node.args[1:2] + [kw.value for kw in node.keywords if kw.arg == "path"]
    return any(isinstance(p, ast.Constant) and p.value == "chat" for p in paths)


def chat_url_sites(source: str) -> list[int]:
    """Lines where *source* reaches the Ollama ``/api/chat`` URL: the helper by name, import or path call."""
    found = []
    for node in ast.walk(parse(source)):
        if _name_of(node) == _CHAT_URL_HELPER or _is_chat_path_call(node):
            found.append(node.lineno)
        elif isinstance(node, ast.ImportFrom) and any(a.name == _CHAT_URL_HELPER for a in node.names):
            found.append(node.lineno)
    return found


def _paths(root: Path) -> list[str]:
    try:
        return [rel for rel in tracked_paths(root, *_ROOTS) if rel.endswith(".py")]
    except EmptyEnumeration:
        return []


def _population(root: Path) -> list[str]:
    return [rel for rel in _paths(root) if _is_scanned(rel)]


REACH = declare(
    "ollama-single-payload-builder-23416-scan",
    discover=_population,
    what="non-test Python modules that could build an Ollama chat request",
    roots=_ROOTS,
    # New in #23416, so no base to compute from (#19676): pinned mid-window against 4332 measured modules
    # (tracked .py under _ROOTS, minus skipped parts, test-named files and the two exempt modules).
    floor=4182,
    growth=300,
)


def test_the_detector_sees_a_second_builder_reaching_the_chat_url():
    second_builder = (
        "from autobot_shared.ollama_urls import ollama_chat_url\n"
        "async def stream(base, messages):\n"
        "    payload = {'model': 'm', 'messages': messages, 'stream': True}\n"
        "    return await post(ollama_chat_url(base), json=payload)\n"
    )
    assert chat_url_sites(second_builder) == [1, 4]
    assert chat_url_sites("urls.ollama_chat_url(base)") == [1]
    assert chat_url_sites("ollama_api_url(base, 'chat')") == [1]
    assert chat_url_sites("ollama_api_url(base, path='chat')") == [1]


@pytest.mark.parametrize(
    "source",
    [
        "ollama_generate_url(base)",
        "ollama_api_url(base, 'tags')",
        "x = 'see ollama_chat_url'  # ollama_chat_url is the helper",
        '"""A docstring naming ollama_chat_url."""',
        "payload = {'model': 'm', 'messages': [], 'stream': True}",
    ],
)
def test_the_detector_ignores_other_urls_prose_and_a_payload_with_no_url(source):
    assert not chat_url_sites(source)


def test_the_builder_module_is_the_only_one_reaching_the_chat_url():
    root = repo_root()
    population = REACH.examined(root)
    builder_text = (root / _BUILDER).read_text(encoding="utf-8")
    assert chat_url_sites(builder_text), "the detector no longer sees the builder module: it is blind, not clean"
    sites_by_file, unparsed, scanned = {}, [], 0
    for rel in population:
        try:
            sites = chat_url_sites((root / rel).read_text(encoding="utf-8", errors="replace"))
        except SyntaxError as exc:
            unparsed.append(f"{rel}: {exc.msg} (line {exc.lineno})")
            continue
        scanned += 1
        if sites:
            sites_by_file[rel] = sites
    assert not unparsed, "production modules the guard could not parse: " + "; ".join(unparsed)
    REACH.completed(scanned, root)
    unlisted = {rel: lines for rel, lines in sites_by_file.items() if len(lines) != _ALLOWED.get(rel, 0)}
    stale = [rel for rel in _ALLOWED if rel not in sites_by_file]
    assert not unlisted, f"build Ollama chat requests with {_BUILDER} (build_request_data), not here: {unlisted}"
    assert not stale, f"allowlisted files that no longer reach the chat URL (remove them): {stale}"
