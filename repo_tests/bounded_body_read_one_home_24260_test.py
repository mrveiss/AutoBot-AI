# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A size-limited read of an outbound answer goes through ``autobot_shared.http_body`` (#24260).

One ``response.content.read(limit)`` returns only what has arrived, so a longer answer is cut short in silence.
Flagged in every tracked non-test Python file: ``.read(<limit>)`` on ``<x>.content``, on a name ``content``, or on
a name bound to ``<x>.content``. ``read()`` and ``read(-1)`` read to the end and pass. Not seen: a stream handed
to another function and read there.
"""

from __future__ import annotations

import ast
import re

import pytest
from repo_tests._paths import repo_root

from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import tracked_paths

_TEST = re.compile(r"(^|/)(tests?/|test_[^/]*\.py$|[^/]*_test\.py$|conftest\.py$)")
#: The files that limit an outbound body today; the sweep is void if it does not reach them.
_ANCHORS = frozenset(
    {
        "autobot_shared/security/ssrf_guard.py",
        "autobot_shared/robots_text.py",
        "autobot-backend/agent_loop/search/config_declared_provider.py",
        "autobot-backend/api/marketplace_sources.py",
        "autobot-backend/media/link/pipeline.py",
        "autobot-backend/web_fetch/fetcher.py",
    }
)


def _is_content(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == "content"


def _reads_to_the_end(call: ast.Call) -> bool:
    limits = [*call.args, *(k.value for k in call.keywords)]
    return not limits or ast.unparse(limits[0]) == "-1"


def limited_reads(source: str) -> list[int]:
    """Lines where *source* reads a response body once with a limit."""
    tree = parse_cache.parse(source)
    streams = {"content"} | {
        target.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign | ast.AnnAssign) and _is_content(node.value)
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Name)
    }
    return sorted(
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "read"
        and (_is_content(node.func.value) or getattr(node.func.value, "id", None) in streams)
        and not _reads_to_the_end(node)
    )


def test_no_single_limited_read_of_a_response_body() -> None:
    root = repo_root()
    files = frozenset(rel for rel in tracked_paths(root, "*.py") if not _TEST.search(rel))
    reached = _ANCHORS & files
    assert len(reached) == len(_ANCHORS), f"the sweep did not reach: {sorted(_ANCHORS - files)}"
    found = []
    for rel in sorted(files):
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        if "content" in text and "read" in text:
            found += [f"{rel}:{line}" for line in limited_reads(text)]
    assert not found, f"use autobot_shared.http_body.read_limited (#24260): {found}"


@pytest.mark.parametrize(
    "source",
    [
        "async def f(response):\n    return await response.content.read(100)\n",
        "async def f(resp):\n    return await resp.content.read(LIMIT + 1)\n",
        "async def f(resp):\n    return await resp.content.read(n=100)\n",
        "async def f(content):\n    return await content.read(100)\n",
        "async def f(resp):\n    stream = resp.content\n    return await stream.read(100)\n",
        "async def f(resp):\n    stream: StreamReader = resp.content\n    return await stream.read(100)\n",
    ],
)
def test_each_limited_read_is_flagged(source: str) -> None:
    assert limited_reads(source)


def test_whole_reads_and_other_streams_pass() -> None:
    source = (
        "async def f(resp, upload):\n"
        "    await resp.content.read()\n"
        "    await resp.content.read(-1)\n"
        "    await upload.read(100)\n"
        "    await resp.content.readexactly(4)\n"
        "    resp.content.iter_chunked(100)\n"
    )
    assert not limited_reads(source)
