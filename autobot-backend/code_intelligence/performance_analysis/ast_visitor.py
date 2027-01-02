# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Performance AST Visitor

Issue #381: Extracted from performance_analyzer.py god class refactoring.
#24524: the rules live in ``loop_rules``, ``async_rules`` and ``resource_rules``;
this visitor runs them over one module.
"""

import ast
from typing import List

from code_intelligence.shared.scope_walk import iter_in_context

from . import async_rules, loop_rules, resource_rules
from .rule_context import RuleContext
from .types import PerformanceIssue


class PerformanceASTVisitor(ast.NodeVisitor):
    """AST visitor for performance pattern analysis."""

    def __init__(self, file_path: str, source_lines: List[str]):
        """Initialize AST visitor with the file it reports on."""
        self.context = RuleContext(file_path, source_lines)
        self.findings: List[PerformanceIssue] = []

    def visit_Module(self, node: ast.Module) -> None:
        """Run every rule over the module."""
        ctx = self.context
        contexts = list(iter_in_context(node))
        self.findings.extend(loop_rules.find_nested_loops(ctx, contexts))
        self.findings.extend(loop_rules.find_queries_in_loops(ctx, contexts, node))
        self.findings.extend(loop_rules.find_requests_in_loops(ctx, contexts))
        self.findings.extend(loop_rules.find_string_building(ctx, contexts, node))
        self.findings.extend(async_rules.find_calls_blocking_the_loop(ctx, contexts))
        self.findings.extend(async_rules.find_sequential_awaits(ctx, node))
        self.findings.extend(resource_rules.find_list_lookups(ctx, node))
        self.findings.extend(resource_rules.find_unclosed_resources(ctx, node))
        for each in contexts:
            if isinstance(each.node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.findings.extend(resource_rules.find_unclosed_resources(ctx, each.node))
                self.findings.extend(resource_rules.find_repeated_computations(ctx, each.node))
