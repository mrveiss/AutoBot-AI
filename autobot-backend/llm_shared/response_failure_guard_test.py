# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#22602 -- a chat call whose ``.content`` is read must check the returned error first.

``LLMService.chat`` / ``chat_completion`` return ``LLMResponse(content="", error=...)`` on an
admission timeout, a fallback exhaustion or an over-budget refusal. A caller that reads ``.content``
without asking ``response_failed`` (or reading ``.error``) turns that into an empty answer.

Scope (declared, not implied): every non-test ``*.py`` under ``autobot-backend/`` and
``autobot_shared/``. The detector is per function: a function that calls ``.chat(`` or
``.chat_completion(`` AND reads an attribute named ``content`` AND neither calls ``response_failed``
nor reads ``.error`` is flagged. A caller that reads content in a different function than the one
that made the call is NOT seen -- that is the detector's blind spot, stated here. A second blind
spot: a response passed to a helper that reads ``.content`` for the caller, or read via ``getattr`` /
a dict, is not seen, and a non-chat ``.generate`` that returns an ``LLMResponse`` is not matched.
``logger.error(...)`` is a log call, not a check: ``.error`` counts only as a read, never as a call.
``knowledge/pipeline/cognifiers/`` is excluded: it is fixed by its own PR (#22596).

``HELD`` is the ratchet: each entry is a caller still unchecked, with the reason it is not fixed
here. It may only shrink -- a fixed caller left in ``HELD`` fails as stale.
"""

import ast
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[1]
_SCANNED = (_BACKEND, _BACKEND.parent / "autobot_shared")
_CALLS = frozenset({"chat", "chat_completion"})
_EXCLUDED_PARTS = ("knowledge/pipeline/cognifiers/", "/tests/", "node_modules", "/venv/", "/.venv/")

_NEXT = "next slice of #22602 (12-caller cap per PR)"
_SKILL = "skills may not import llm_shared; helper needs an autobot_shared home"

#: Callers still reading content unchecked. Value = why. Keys are `path-from-repo-root::function`.
HELD = {
    "autobot-backend/agents/librarian_assistant.py::_create_research_summary": "held by open PR #22460",
    "autobot-backend/agents/librarian_assistant.py::assess_content_quality": "held by open PR #22460",
    "autobot-backend/api/codebase_analytics/analyzers.py::detect_hardcodes_and_debt_with_llm": "held by open PR #22462",
    "autobot-backend/intelligence/intelligent_agent.py::_get_llm_analysis": "file at its 848-line ceiling; split first",
    "autobot-backend/intelligence/streaming_executor.py::_provide_completion_commentary": "held by open PR #22390",
    "autobot-backend/intelligence/streaming_executor.py::_provide_progress_commentary": "held by open PR #22390",
    "autobot-backend/services/autoresearch/routes.py::_default_benchmark": _NEXT,
    "autobot-backend/services/autoresearch/routes.py::register_optimization_target": _NEXT,
    "autobot-backend/skills/builtin/skill_router.py::_llm_rerank": _SKILL,
    "autobot-backend/skills/builtin/skill_researcher.py::_query_sources": _NEXT,
    "autobot-backend/skills/builtin/skill_researcher.py::_synthesize": _NEXT,
    "autobot-backend/skills/generator.py::generate": _NEXT,
}


def _is_error_read(node: ast.AST, called: set[int]) -> bool:
    """True for an ``.error`` attribute READ -- not the method of a ``logger.error(...)`` style call."""
    return isinstance(node, ast.Attribute) and node.attr == "error" and id(node) not in called


def _unchecked(source: str) -> list[str]:
    """Names of functions in ``source`` that call chat, read ``.content`` and never check an error."""
    flagged = []
    for fn in ast.walk(ast.parse(source)):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        nodes = list(ast.walk(fn))
        calls_chat = any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in _CALLS for n in nodes
        )
        reads_content = any(isinstance(n, ast.Attribute) and n.attr == "content" for n in nodes)
        called = {id(n.func) for n in nodes if isinstance(n, ast.Call)}
        checks = any(_is_error_read(n, called) for n in nodes) or any(
            isinstance(n, ast.Name) and n.id == "response_failed" for n in nodes
        )
        if calls_chat and reads_content and not checks:
            flagged.append(fn.name)
    return flagged


def _scan() -> tuple[set[str], int]:
    """(unchecked callers as `path::function`, files parsed)."""
    root = _BACKEND.parent
    found: set[str] = set()
    parsed = 0
    for base in _SCANNED:
        for path in base.rglob("*.py"):
            rel = path.relative_to(root).as_posix()
            if (
                path.name.endswith("_test.py")
                or path.name.startswith("test_")
                or any(part in f"/{rel}" for part in _EXCLUDED_PARTS)
            ):
                continue
            try:
                found.update(f"{rel}::{name}" for name in _unchecked(path.read_text(encoding="utf-8")))
            except (SyntaxError, UnicodeDecodeError):
                continue
            parsed += 1
    return found, parsed


_UNCHECKED = "async def f(llm):\n    r = await llm.chat([])\n    return r.content\n"
_VIA_HELPER = (
    "async def f(llm):\n    r = await llm.chat([])\n    if response_failed(r, what='x'):\n        return ''\n"
    "    return r.content\n"
)
_VIA_ERROR = "async def f(llm):\n    r = await llm.chat([])\n    if r.error:\n        return ''\n    return r.content\n"


_LOG_ONLY = (
    "async def f(llm):\n    r = await llm.chat([])\n    logger.error('x')\n    self.logger.error('y')\n"
    "    return r.content\n"
)


def test_logger_error_is_not_a_check() -> None:
    """Negative control: a log call named ``error`` must not satisfy the detector."""
    assert _unchecked(_LOG_ONLY) == ["f"]


def test_planted_unchecked_caller_is_flagged() -> None:
    """Positive control: the detector sees the pattern it exists for."""
    assert _unchecked(_UNCHECKED) == ["f"]


def test_a_checked_caller_is_not_flagged() -> None:
    assert _unchecked(_VIA_HELPER) == []
    assert _unchecked(_VIA_ERROR) == []


def test_no_new_unchecked_chat_caller() -> None:
    found, parsed = _scan()
    assert parsed > 500, f"scan reached only {parsed} files; the guard is not looking at the tree"
    new = sorted(found - HELD.keys())
    assert not new, f"chat callers read .content without response_failed(...) / .error (#22602): {new}"


def test_held_entries_are_still_unchecked() -> None:
    """The ratchet only goes down: a fixed caller must leave HELD."""
    found, _ = _scan()
    stale = sorted(HELD.keys() - found)
    assert not stale, f"fixed or moved callers still listed in HELD: {stale}"
