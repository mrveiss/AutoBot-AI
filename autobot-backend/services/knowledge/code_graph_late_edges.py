# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Second-phase call resolution for one index run (#22985).

A file resolves its calls against the nodes known when it is visited, so a call into a file that sorts later was
written unresolved. Once the run has visited every file, the calls that were left unresolved are resolved again
and only those whose resolution changed are rewritten (metadata only: the documents and embeddings stay).
"""

from collections.abc import Awaitable, Callable
from typing import Any

from autobot_shared.code_graph import SuffixIndexedIds, resolve_call
from autobot_shared.logging_manager import get_logger
from services.knowledge.code_graph_records import WriteFenced, _build_edge_metadata, edge_id

logger = get_logger(__name__)


def _changed_resolutions(pending: list, known_ids: set) -> list:
    """The pending (caller id, edge, first resolution) calls whose resolution differs now."""
    changed = []
    for caller_id, edge, first in pending:
        new = resolve_call(edge["target_name"], edge["module_path"], edge["current_class"], known_ids)
        if (new.target_id, new.origin, new.candidate_count) != (first.target_id, first.origin, first.candidate_count):
            changed.append((caller_id, edge, new))
    return changed


def blocked_by_failed_targets(pending_by_file: dict[str, list], known_ids: set, failed_ids: set) -> list[str]:
    """The files with a pending call that would resolve differently had *failed_ids* (nodes whose store failed) been
    written. Their cached hash must go: once the target is stored on a later run, an unchanged caller would otherwise
    be hash-skipped and its edge stay unresolved until the caller changes or a forced run. Only unresolved calls are
    pending, so a resolved call the failed node would make ambiguous is not caught: that class is #23521.
    """
    if not failed_ids:
        return []
    known = known_ids if isinstance(known_ids, SuffixIndexedIds) else SuffixIndexedIds(known_ids)
    failed = SuffixIndexedIds(failed_ids)

    def blocked(edge: dict) -> bool:
        """A call resolves among the ids ending in its name only, so just those are compared: no copy of the index."""
        name = edge["target_name"]
        if not (extra := failed.named(name)):
            return False
        args = (name, edge["module_path"], edge["current_class"])
        now, then = resolve_call(*args, known), resolve_call(*args, known.named(name) | extra)
        return (now.target_id, now.candidate_count) != (then.target_id, then.candidate_count)

    return [rel_path for rel_path, pending in pending_by_file.items() if any(blocked(e) for _c, e, _f in pending)]


async def re_resolve_late_edges(
    pending_by_file: dict[str, list],
    known_ids: set,
    source_id: str,
    write_metadata: Callable[..., Awaitable[None]],
    aggregate: Any,
) -> list[str]:
    """Rewrite the edges whose call now resolves and move them from unresolved to resolved in *aggregate*.

    *write_metadata* is the indexer's fenced edge-metadata rewrite. A lost lease is raised; any other write
    failure is logged, the file's edges stay as first written, and its rel_path is returned so it can be retried.
    """
    failed: list[str] = []
    for rel_path, pending in pending_by_file.items():
        if not (changed := _changed_resolutions(pending, known_ids)):
            continue
        ids = [edge_id(caller_id, edge["target_name"]) for caller_id, edge, _ in changed]
        metas = [_build_edge_metadata(caller_id, edge, new, rel_path, source_id) for caller_id, edge, new in changed]
        try:
            await write_metadata(ids=ids, metadatas=metas)
        except WriteFenced:
            raise
        except Exception as exc:
            logger.warning("%s: late call resolution failed, edges stay as first written: %s", rel_path, exc)
            failed.append(rel_path)
            continue
        fixed = sum(1 for _caller_id, _edge, new in changed if new.resolved)
        aggregate.resolved_edges += fixed
        aggregate.unresolved_edges -= fixed
    return failed
