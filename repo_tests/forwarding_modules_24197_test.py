# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No new forwarding module, and the ones still left are listed by name (#24197).

A forwarding module holds only a docstring, imports and ``__all__``: a second route to code that lives
elsewhere. ``__init__.py`` (a package's surface), ``conftest.py`` and test files are not judged.
A module that forwards but also holds code of its own is outside this rule.

Both lists are exact. A new one fails, and so does an entry whose module is gone or now holds code.
"""

from __future__ import annotations

import ast

from repo_tests._paths import repo_root

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import tracked_paths

#: Imported for what the import registers (tasks, routes) or named like the package it loads. They stay.
_STAYS = frozenset(
    {
        "autobot-backend/api/codebase_analytics/routes.py",
        "autobot-backend/llc/scheduler/celery_tasks.py",
        "autobot-backend/workflow_templates.py",
    }
)
#: Left to remove under #24197. Delete the entry with the file; never add one.
_STILL_TO_REMOVE = frozenset(
    {
        "autobot-backend/code_intelligence/security_analyzer.py",
        "autobot-backend/code_intelligence/shared/line_index.py",
        "autobot-backend/constants/api_constants.py",
        "autobot-backend/constants/error_constants.py",
        "autobot-backend/constants/model_constants.py",
        "autobot-backend/constants/path_constants.py",
        "autobot-backend/constants/redis_constants.py",
        "autobot-backend/constants/status_enums.py",
        "autobot-backend/constants/terminal_constants.py",
        "autobot-backend/constants/threshold_constants.py",
        "autobot-backend/knowledge/memory_graph/hybrid_scorer.py",
        "autobot-backend/knowledge/memory_graph/query_processor.py",
        "autobot-backend/llc/services/after_commit.py",
        "autobot-backend/llm_shared/response_failure.py",
        "autobot-backend/middleware/proxy_utils.py",
        "autobot-backend/monitoring/prometheus_metrics.py",
        "autobot-backend/plugin_sdk/base.py",
        "autobot-backend/plugin_sdk/hooks.py",
        "autobot-backend/security/upload_filename_policy.py",
        "autobot-backend/services/chat_knowledge_service.py",
        "autobot-backend/user_management/models/audit.py",
        "autobot-backend/user_management/models/base.py",
        "autobot-backend/user_management/models/role.py",
        "autobot-backend/user_management/models/team.py",
        "autobot-backend/user_management/schemas/user.py",
        "autobot-backend/user_management/services/team_service.py",
        "autobot-backend/utils/chat_exceptions.py",
        "autobot-slm-backend/monitoring/prometheus_metrics.py",
        "autobot-slm-backend/user_management/models/api_key.py",
        "autobot-slm-backend/user_management/models/base.py",
        "autobot-slm-backend/user_management/models/role.py",
        "autobot-slm-backend/user_management/models/sso.py",
        "autobot-slm-backend/user_management/schemas/user.py",
        "autobot-slm-backend/user_management/services/base_service.py",
    }
)
#: About nine tenths of the modules judged today, so a sweep that stops looking cannot pass.
_MIN_MODULES = 4500


def is_forwarding_module(source: str) -> bool:
    imports = 0
    for node in parse_cache.parse(source).body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            imports += getattr(node, "module", None) != "__future__"
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if not all(isinstance(t, ast.Name) and t.id == "__all__" for t in targets):
                return False
        elif not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)):
            return False
    return imports > 0


def _judged(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return name not in ("__init__.py", "conftest.py") and not is_test_filename(name)


def _sweep() -> tuple[frozenset[str], int]:
    """``(forwarding modules, modules parsed)`` over the tracked Python files."""
    root, found, parsed = repo_root(), set(), 0
    for rel in filter(_judged, tracked_paths(root, "*.py")):
        try:
            forwards = is_forwarding_module((root / rel).read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        parsed += 1
        if forwards:
            found.add(rel)
    return frozenset(found), parsed


def test_the_forwarding_modules_are_exactly_the_listed_ones() -> None:
    found, parsed = _sweep()
    assert parsed >= _MIN_MODULES, f"parsed only {parsed} modules: the sweep is not looking at the tree"
    listed = _STAYS | _STILL_TO_REMOVE
    assert not found - listed, f"import from the home instead of adding a forwarding module: {sorted(found - listed)}"
    assert not listed - found, f"delete these entries, the module no longer forwards: {sorted(listed - found)}"


def test_a_forwarding_module_is_recognised() -> None:
    assert is_forwarding_module('"""Doc."""\nfrom __future__ import annotations\nfrom a import b\n__all__ = ["b"]\n')


def test_every_way_of_writing_the_export_list_is_recognised() -> None:
    assert is_forwarding_module('from a import b\n__all__: list[str] = ["b"]\n')
    assert is_forwarding_module('from a import b\n__all__ = []\n__all__ += ["b"]\n')


def test_a_module_with_code_of_its_own_is_not() -> None:
    assert not is_forwarding_module("from a import b\nc: int = 1\n")
    assert not is_forwarding_module("from a import b\nc = b()\n")
    assert not is_forwarding_module('"""Only a docstring."""\n')
