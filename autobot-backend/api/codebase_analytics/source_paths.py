# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Shared path constants and helpers for code-source clone directories (#11129)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from autobot_shared.security.path_validator import code_sources_base

if TYPE_CHECKING:
    from .source_models import CodeSource

# #13149: derived from the canonical project root instead of a hardcoded
# `/opt/autobot` literal, so a dev checkout clones sources under the checkout
# rather than reading/writing the live install's clone directory.
CODE_SOURCES_BASE: Path = code_sources_base()


def make_clone_path(source_id: str) -> str:
    """Return the canonical clone path for a source ID."""
    return str(CODE_SOURCES_BASE / source_id)


def owns_clone_dir(source: CodeSource) -> bool:
    """True when ``clone_path`` is the managed directory of this very source, the only one it may delete (#12358)."""
    if not source.clone_path:
        return False
    return Path(source.clone_path).resolve() == CODE_SOURCES_BASE.resolve() / source.id


def holds_foreign_clone(source: CodeSource) -> bool:
    """True when ``clone_path`` is a managed directory that is not this source's own (#12358).

    That is another source's checkout, or the directory holding all of them. A path that cannot be resolved
    counts as foreign, so callers fail closed.
    """
    if not source.clone_path:
        return False
    try:
        inside = Path(source.clone_path).resolve().is_relative_to(CODE_SOURCES_BASE.resolve())
        return inside and not owns_clone_dir(source)
    except (OSError, RuntimeError, ValueError):  # a link loop, or a NUL byte in the path
        return True
