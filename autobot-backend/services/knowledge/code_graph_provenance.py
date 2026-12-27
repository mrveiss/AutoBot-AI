# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How and when the code graph was built (#13508), split out of ``code_indexer``.

``code_indexer`` re-exports the names its importers use, so existing imports are unchanged.
The read-only git helpers behind ``graph_commits_behind`` moved here too (#23235): a
grandfathered file may not grow past its merge-base size.
"""

import asyncio
import re
import subprocess  # nosec B404  # read-only git queries for graph provenance (#13508)
from dataclasses import dataclass
from dataclasses import fields as dataclass_fields
from pathlib import Path
from typing import Any

from api.source_scope import require_source_id
from autobot_shared.env_utils import env_int
from autobot_shared.git_probe import run_git
from autobot_shared.logging_manager import get_logger
from services.knowledge.code_graph_records import call_collection
from services.knowledge.code_index_versioning import EXTRACTOR_VERSION, grammar_versions_json

logger = get_logger(__name__)

# One provenance document per code SOURCE (#21010), at a fixed id so a run overwrites the
# previous record instead of accumulating history. ``_PROVENANCE_ID`` is the id of the single
# per-collection record written before #21010: it describes no source, so no reader returns it.
_PROVENANCE_ID = "code_graph::provenance"
_PROVENANCE_RECORD_TYPE = "graph_provenance"


def provenance_id(source_id: str) -> str:
    """The id of *source_id*'s provenance record (#21010)."""
    return f"{_PROVENANCE_ID}::{require_source_id(source_id, 'code-graph provenance read')}"


@dataclass
class GraphProvenance:
    """How and when the code graph was built (#13508).

    Absence of this record means **unknown**, never fresh: a collection indexed
    before provenance existed must not read as current, which is why every
    consumer goes through ``load_graph_provenance`` returning ``None`` rather
    than a zero-valued default.

    ``nodes``/``edges``/``resolved_edges`` describe **the graph**, counted from the
    collection. ``last_run_*`` describe the run that wrote this record. Keeping
    them apart is the point: an incremental run extracts nothing, and per-run
    totals would report a healthy graph as empty.

    Every field carries a default so a record written by an older version stays
    readable — a missing field must degrade one value, not the whole record.
    """

    source_id: str = ""
    root_dir: str = ""
    indexed_at_commit: str = ""
    indexed_at: str = ""
    extractor_version: int = 0
    # #21316: JSON of the tree-sitter runtime + grammar versions that parsed the graph; "" = unknown.
    grammar_versions: str = ""
    # #23514: the model that embedded the graph; "" = written before the name was recorded.
    embedding_model: str = ""
    files_with_extractor: int = 0
    files_total: int = 0
    nodes: int = 0
    edges: int = 0
    resolved_edges: int = 0
    unresolved_edges: int = 0
    last_run_nodes_stored: int = 0
    last_run_failures: int = 0

    @property
    def extractor_coverage(self) -> float:
        """Fraction of the code the registry recognises that this indexer can read.

        Deliberately not called "coverage": it says nothing about whether those
        files were successfully extracted on any given run, only that a grammar
        exists for them (#13510).
        """
        return self.files_with_extractor / self.files_total if self.files_total else 0.0

    @property
    def resolution_rate(self) -> float:
        """Fraction of edges in the graph that resolved to a known node."""
        return self.resolved_edges / self.edges if self.edges else 0.0

    @property
    def is_current_extractor(self) -> bool:
        """Whether the graph was built by the extractor AND the grammars this process is running (#21316)."""
        return self.extractor_version == EXTRACTOR_VERSION and self.grammar_versions == grammar_versions_json()


def _log_provenance(provenance: GraphProvenance) -> None:
    """Log the graph totals and the run's own outcome beside them (#13508)."""
    logger.info(
        "code_indexer: graph provenance commit=%s coverage=%d/%d nodes=%d edges=%d "
        "resolved=%d run(stored=%d failed=%d)",
        provenance.indexed_at_commit[:12] or "unknown",
        provenance.files_with_extractor,
        provenance.files_total,
        provenance.nodes,
        provenance.edges,
        provenance.resolved_edges,
        provenance.last_run_nodes_stored,
        provenance.last_run_failures,
    )


async def load_graph_provenance(collection: Any, source_id: str) -> "GraphProvenance | None":
    """Return how *source_id*'s graph in *collection* was built, or ``None`` if unknown.

    ``None`` covers every uncertain case — no record, an unreadable store, a
    record this build cannot parse. A collection indexed before #13508 has no
    record and therefore reads as unknown, never as fresh, which is the
    constraint the issue is explicit about.

    Async because the read is blocking store I/O; the first caller on an event
    loop would otherwise stall it.
    """
    try:
        found = await call_collection(collection.get, ids=[provenance_id(source_id)], include=["metadatas"])
    except Exception as exc:
        logger.warning("code_indexer: could not read graph provenance: %s", exc)
        return None
    metadatas = (found or {}).get("metadatas") or []
    if not metadatas or not isinstance(metadatas[0], dict):
        return None
    known = {f.name for f in dataclass_fields(GraphProvenance)}
    payload = {k: v for k, v in metadatas[0].items() if k in known}
    try:
        return GraphProvenance(**payload)
    except TypeError as exc:
        logger.warning("code_indexer: graph provenance record is not readable: %s", exc)
        return None


# Bound on the read-only git calls provenance makes; never hard-coded inline.
_GIT_TIMEOUT_SECONDS = env_int("AUTOBOT_CODE_INDEX_GIT_TIMEOUT_SECONDS", 10)


def _git(root_dir: str, *args: str) -> str:
    """Run a read-only git command in *root_dir*; empty string on any failure.

    #13508: provenance must degrade to "unknown" rather than raise. A checkout
    without git, a detached worktree, or a missing binary all mean the same thing
    to a consumer — the commit could not be determined — and none of them should
    fail an index run that otherwise succeeded.
    """
    try:
        # #16218: the canonical call -- strict env scrub (no GIT_* reaches the child) and a bounded timeout.
        completed = run_git(["-C", root_dir, *args], timeout=_GIT_TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("code_indexer: git %s failed in %s: %s", args, root_dir, exc)
        return ""
    return completed.stdout.strip() if completed.returncode == 0 else ""


def _git_head_commit(root_dir: str) -> str:
    """Full SHA of *root_dir*'s HEAD, or "" when it cannot be determined."""
    return _git(root_dir, "rev-parse", "HEAD")


_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")


def _provenance_comparable(provenance: "GraphProvenance", root_dir: str) -> bool:
    """False when the record cannot answer staleness for *root_dir*: another extractor, tree or unsafe commit id."""
    if not provenance.is_current_extractor:
        logger.info(
            "code_indexer: graph was built by extractor version %s, running %s — staleness unanswerable (#13508)",
            provenance.extractor_version,
            EXTRACTOR_VERSION,
        )
        return False
    if provenance.root_dir and provenance.root_dir != str(Path(root_dir).resolve()):
        return False
    # Validated before reaching a subprocess: this value came back out of the
    # store, and a commit id is the one untrusted string in this path.
    return bool(_SHA_RE.match(provenance.indexed_at_commit))


async def graph_commits_behind(collection: Any, root_dir: str, source_id: str) -> "int | None":
    """How many commits *root_dir*'s HEAD is ahead of *source_id*'s indexed commit.

    ``None`` means unanswerable, and it is deliberately returned in more cases
    than "no record":

    - the graph was built by a **different extractor version**, so a commit
      distance of 0 would read as "current" for a graph this build cannot trust;
    - the record describes a **different tree** than the one being asked about;
    - the recorded commit is **not in this history** — after a rebase or a
      force-push it is gone, and ``0`` would be the worst possible answer, since
      it reads as current for a graph built on a commit that no longer exists.

    ``0`` therefore means current, and only that. Answered without re-walking the
    repo: one ``rev-list --count``.
    """
    provenance = await load_graph_provenance(collection, source_id)
    if provenance is None or not provenance.indexed_at_commit:
        return None
    if not _provenance_comparable(provenance, root_dir):
        return None
    counted = await asyncio.to_thread(_git, root_dir, "rev-list", "--count", f"{provenance.indexed_at_commit}..HEAD")
    if not counted.isdigit():
        return None
    return int(counted)
