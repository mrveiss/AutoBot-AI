# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Names and source text of AST nodes, shared by the code analyzers (#18132)."""

import ast
from typing import List

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


def get_call_name(node: ast.Call) -> str | None:
    """Dotted name of a call (``a.b.c``), or ``None`` when it has no name."""
    if isinstance(node.func, ast.Name):
        return node.func.id
    elif isinstance(node.func, ast.Attribute):
        parts = []
        current: ast.expr = node.func
        while isinstance(current, ast.Attribute):
            parts.append(current.attr)
            current = current.value
        if isinstance(current, ast.Name):
            parts.append(current.id)
        return ".".join(reversed(parts))
    return None


def is_enum_class(node: ast.ClassDef) -> bool:
    """True when a base is named like an enum or a flag; its members name kinds."""
    bases = (base.attr if isinstance(base, ast.Attribute) else getattr(base, "id", "") for base in node.bases)
    return any(base.endswith(("Enum", "Flag")) for base in bases)


def get_source_segment(source_lines: List[str], start: int, end: int) -> str:
    """Source of lines *start* to *end* (1-based, inclusive), or ``""`` when out of range."""
    try:
        if start > 0 and start <= len(source_lines):
            return "\n".join(source_lines[start - 1 : end])
    except Exception:
        logger.debug("Suppressed exception in try block", exc_info=True)
    return ""
