# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The per-file pass of ``AntiPatternDetector.analyze_file`` (#6757, #22621).

Runs the rules that need one file only (god_class, feature_envy, long_method,
long_parameter_list, lazy_class) on the caller's detector. It is synchronous and
needs no event loop: the parse and rule methods are coroutines that never suspend.
"""

import ast
from typing import Any, Coroutine, Dict, List

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


def _parse_uncached(file_path: str, content: str) -> ast.AST:
    """Parse without keeping the tree: a per-file pass reads each file once."""
    return ast.parse(content, filename=file_path)


def _finish_now(coro: Coroutine[Any, Any, Any]) -> Any:
    """The result of a coroutine that never suspends, without an event loop."""
    try:
        coro.send(None)
    except StopIteration as done:
        return done.value
    coro.close()
    raise RuntimeError("a per-file detector suspended: analyze_file cannot await")


async def _file_patterns(detector: Any, file_path: str, counts: Dict[str, Any]) -> List[Any]:
    """Index one file in *detector* and run the per-file rules; fills *counts* as far as the file gets."""
    module_info = await detector._parse_file(file_path, parse=_parse_uncached)
    if not module_info:
        return []
    detector.modules = {module_info.name: module_info}
    detector.classes = {f"{module_info.name}.{cls.name}": cls for cls in module_info.classes}
    detector.all_defined_names = {cls.name for cls in module_info.classes}
    detector.all_defined_names.update(module_info.functions)
    counts.update(parsed=True, class_count=len(module_info.classes), function_count=len(module_info.functions))

    patterns: List[Any] = []
    patterns.extend(await detector._detect_god_classes())
    patterns.extend(await detector._detect_feature_envy())
    patterns.extend(await detector._detect_long_methods())
    patterns.extend(await detector._detect_long_parameter_lists())
    patterns.extend(await detector._detect_lazy_classes())
    counts["completed"] = True
    return patterns


def analyze_one_file(detector: Any, file_path: str) -> Dict[str, Any]:
    """One file's findings, per-type summary and counts. *detector* must have an empty index of its own."""
    counts = {"parsed": False, "completed": False, "class_count": 0, "function_count": 0}
    try:
        patterns = _finish_now(_file_patterns(detector, file_path, counts))
    except Exception as exc:
        logger.error("analyze_file error for %s: %s", file_path, exc)
        patterns = []

    summary: Dict[str, int] = {}
    for p in patterns:
        k = p.pattern_type.value
        summary[k] = summary.get(k, 0) + 1

    return {
        "file_path": file_path,
        "anti_patterns": [p.to_dict() for p in patterns],
        "summary": summary,
        **counts,
    }
