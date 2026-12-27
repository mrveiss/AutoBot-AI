# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a code-index run counted, per file and in total; split out of ``code_indexer`` (past its size ceiling)."""

from dataclasses import dataclass, field
from pathlib import Path

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


@dataclass
class CodeIndexResult:
    success: int = 0
    failed: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)
    # #13510: extension -> count of code files this indexer has no grammar for.
    # Reported rather than dropped at collection time, so a consumer can tell an
    # under-covered graph from a complete one.
    unsupported_extensions: dict[str, int] = field(default_factory=dict)
    # #13508: edge-resolution roll-up. Already computed per file to build the edge
    # metadata; totalling it is what turns a resolver regression into a number
    # that goes down, rather than something inferred from a wrong answer later.
    nodes: int = 0
    edges: int = 0
    resolved_edges: int = 0
    unresolved_edges: int = 0
    files_with_extractor: int = 0
    files_total: int = 0
    embedded: int = 0  # #23514: units sent to the embedding model
    reused: int = 0  # units whose stored embedding was kept


def record_unsupported_code(aggregate: CodeIndexResult, unsupported: "list[Path]") -> None:
    """#13510: code the registry recognises but no grammar here can read.

    Counted rather than dropped, so a partially covered graph says so.
    """
    aggregate.skipped += len(unsupported)
    if unsupported:
        counts: dict[str, int] = {}
        for path in unsupported:
            suffix = path.suffix.lower()
            counts[suffix] = counts.get(suffix, 0) + 1
        aggregate.unsupported_extensions = counts
        logger.info(
            "code_indexer: %d code file(s) skipped — no extractor for %s (#13510)", len(unsupported), sorted(counts)
        )


def fold_file_result(aggregate: CodeIndexResult, result: CodeIndexResult) -> None:
    """Fold one file's result into the directory aggregate."""
    aggregate.success += result.success
    aggregate.failed += result.failed
    aggregate.skipped += result.skipped
    aggregate.errors.extend(result.errors)
    aggregate.nodes += result.nodes
    aggregate.edges += result.edges
    aggregate.resolved_edges += result.resolved_edges
    aggregate.unresolved_edges += result.unresolved_edges
    aggregate.embedded += result.embedded
    aggregate.reused += result.reused
