# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Walk a syntax tree without recursion (#22621).

A tree-sitter tree is as deep as its input makes it (a long chain of operators, or the error recovery of a
file the grammar cannot read), so a recursive walk fails on depth long before it runs out of memory.
"""

from collections.abc import Callable
from typing import Any


def walk_with_context(root: Any, context: Any, visit: Callable[[Any, Any], Any]) -> None:
    """Pre-order walk of *root*: ``visit(node, context)`` returns the context the node's children see."""
    stack = [(root, context)]
    while stack:
        node, context = stack.pop()
        inner = visit(node, context)
        stack.extend((child, inner) for child in reversed(node.children))
