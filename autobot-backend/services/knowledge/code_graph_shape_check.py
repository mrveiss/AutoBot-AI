# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The code indexer's graph-shape check (#13509), split out of ``code_indexer`` (past its size ceiling).

The imports are deferred so the indexer degrades rather than failing to import if the
``code_intelligence`` package chain is unavailable in a standalone worker context.
"""


def shape_of(extracted: dict) -> str | None:
    """Fingerprint the extractor's own output.

    Language-agnostic on purpose: it reads the emitted nodes/edges rather than re-parsing the source,
    so it cannot disagree with what gets persisted the way an AST-derived signature did.
    """
    try:
        from code_intelligence.fingerprinting.graph_shape import compute_graph_shape_fingerprint  # noqa: PLC0415

        return compute_graph_shape_fingerprint(extracted)
    except Exception:
        return None


def shape_unchanged(stored: str | None, current: str | None) -> bool:
    """Whether a file produced exactly the graph shape stored last run. Any import failure answers False."""
    try:
        from code_intelligence.fingerprinting.graph_shape import shape_matches  # noqa: PLC0415
    except Exception:  # pragma: no cover - defensive
        return False
    return shape_matches(stored, current)
