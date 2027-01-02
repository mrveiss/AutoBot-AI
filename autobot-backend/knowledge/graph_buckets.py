# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Knowledge-graph sections: every ChromaDB knowledge bucket mapped to one graph section (#20945).

``BUCKET_SECTIONS`` is the single registry of which store appears in the knowledge graph. A
collection the registry neither maps nor explicitly excludes is *unmapped*; a guard test fails on
any unmapped collection that holds data, so a new bucket cannot silently stay out of the graph.
Chat conversations and query caches are not KB buckets (maintainer decision 2026-11-06).

Each section has an ``access`` kind (see ``graph_bucket_visibility``); a record is filtered by the
caller's permission FIRST, then counted and paged (``offset``, sorted by collection and id), so a
total never counts what the caller cannot read.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, NamedTuple, Tuple

from autobot_shared import kb_collection_prefixes as kb_prefixes
from autobot_shared.logging_manager import get_logger
from knowledge.backends.async_chromadb_adapter import _chroma_safe_name
from knowledge.code_generations import (
    LEGACY_COLLECTION,
    RUNS_COLLECTION,
    live_generations,
    parse_generation_name,
)
from knowledge.graph_bucket_visibility import (
    OWNER,
    PUBLIC,
    TENANT_ADMIN,
    Viewer,
    record_page,
    visible_records,
)
from knowledge.graph_limits import (
    GRAPH_RAW_SCAN_BUDGET,
    GRAPH_SCAN_LIMIT,
    SCAN_BATCH,
    SECTION_PREVIEW_CHARS,
    SECTION_SAMPLE_LIMIT,
)
from knowledge.index_embedding_space import (
    ACCELERATOR_COLLECTIONS,
    CODE_GRAPH_COLLECTION,
    CODE_INDEX,
    PATTERN_INDEXES,
)
from knowledge.summary_visibility import resolve_sources
from utils.chroma_paging import iter_collection_pages

logger = get_logger(__name__)


@dataclass(frozen=True)
class BucketSection:
    """One graph section: the exact collection names and name prefixes that feed it."""

    key: str
    label: str
    names: Tuple[str, ...] = ()
    prefixes: Tuple[str, ...] = ()
    access: str = OWNER  # who reads a record: PUBLIC (product docs/code), OWNER (per-user), TENANT_ADMIN

    def matches(self, collection: str) -> bool:
        """True for the logical name or the ChromaDB-stored one (``:`` is stored as ``_``, #10743)."""
        stored = _chroma_safe_name(collection)
        return (
            collection in self.names
            or stored in {_chroma_safe_name(n) for n in self.names}
            or any(collection.startswith(p + ":") or stored.startswith(p + "_") for p in self.prefixes)
        )


CODE_SECTION_KEY = "code"  # the one section that also carries the per-codebase nodes (#20945)
MEMORY_SECTION_KEY = "memory"


_MEMORY = (
    "autobot_memory",
    "autobot_lessons",
    "cognition_store",
    "knowledge_vectors",
    "knowledge_summaries",
    "platform:template_kb",
)
_RESEARCH = ("trajectories", "autoresearch_insights", "autoresearch_experiments", "security_findings")
BUCKET_SECTIONS: Tuple[BucketSection, ...] = (
    BucketSection("docs", "Documentation", names=("autobot_docs",), access=PUBLIC),
    BucketSection(MEMORY_SECTION_KEY, "Memory", names=_MEMORY),
    BucketSection(
        CODE_SECTION_KEY,
        "Code analysis",
        names=("autobot_code", CODE_INDEX, *PATTERN_INDEXES, "code_kb", CODE_GRAPH_COLLECTION),
        access=PUBLIC,
    ),
    BucketSection(
        "verbatim",
        "Verbatim and synthesis",
        names=("autobot_verbatim", "autobot_synthesis_architecture", "kb_synthesis"),
    ),
    BucketSection("embeddings", "Media embeddings", names=tuple(ACCELERATOR_COLLECTIONS)),
    BucketSection("research", "Trajectories and research", names=_RESEARCH),
    BucketSection("company", "Company buckets", prefixes=(kb_prefixes.COMPANY_PREFIX,), access=TENANT_ADMIN),
    BucketSection(
        "project",
        "Project buckets",
        prefixes=(kb_prefixes.PROJECT_PREFIX, kb_prefixes.SPRINT_PREFIX),
        access=TENANT_ADMIN,
    ),
    BucketSection("work_item", "Work item buckets", prefixes=(kb_prefixes.WORK_ITEM_PREFIX,), access=TENANT_ADMIN),
    BucketSection("agent", "Agent buckets", prefixes=(kb_prefixes.AGENT_PREFIX,), access=TENANT_ADMIN),
)

# Covered by the Redis fact listing (facts section) or deliberately not sections.
FACT_VECTOR_COLLECTIONS: Tuple[str, ...] = ("autobot_kb",)
#: ``RUNS_COLLECTION`` holds run records and live pointers, not findings (#24434).
EXCLUDED_COLLECTIONS: Tuple[str, ...] = ("semantic_query_cache", "topic_retrieval_cache", RUNS_COLLECTION)  # 2026-11-06
# Created and deleted inside one benchmark run (api/knowledge_rag.py, knowledge/rag_benchmarks.py,
# services/knowledge/autonomous_loop.py), and a Milvus collection that is not a ChromaDB bucket at all.
SCRATCH_COLLECTIONS: Tuple[str, ...] = ("benchmark_run", "real_kb_bench", "loop_eval_bench", "autobot_memories")


def section_for(collection: str) -> BucketSection | None:
    """The section a collection feeds, or None when it is excluded or unmapped."""
    if parse_generation_name(collection):  # #24434: a source's code index is the code collection
        collection = LEGACY_COLLECTION
    return next((s for s in BUCKET_SECTIONS if s.matches(collection)), None)


def _section_in(collection: str, kb: Any) -> BucketSection | None:
    """:func:`section_for`, plus *kb*'s bound collection as memory: an embedding switch renames it (#23775)."""
    if collection == getattr(kb, "chromadb_collection", None) and not is_accounted_for(collection):
        return next(s for s in BUCKET_SECTIONS if s.key == MEMORY_SECTION_KEY)
    return section_for(collection)


def is_accounted_for(collection: str) -> bool:
    """True when the graph either shows the collection or has an explicit reason not to."""
    return (
        section_for(collection) is not None
        or collection in FACT_VECTOR_COLLECTIONS + EXCLUDED_COLLECTIONS + SCRATCH_COLLECTIONS
    )


def _collection_names(listed: List[Any]) -> List[str]:
    return sorted(c if isinstance(c, str) else c.name for c in listed)


async def _shown_code_indexes(client: Any, names: List[str]) -> Tuple[List[str], frozenset, bool]:
    """*names* without the generations nothing reads, the sources whose rows in the old collection are stale
    (#24434), and whether that could not be told: a source is shown from its live generation, every other one
    still from the old collection. Without the pointers neither kind is shown (#24541)."""
    if not any(parse_generation_name(n) for n in names):
        return names, frozenset(), False
    try:
        live = await live_generations(client)
    except Exception as exc:  # the other sections do not depend on the pointers
        logger.warning("Live code indexes unreadable, the code section is incomplete: %s", exc)
        shown = [n for n in names if not parse_generation_name(n) and n != LEGACY_COLLECTION]
        return shown, frozenset(), True
    shown = [n for n in names if not parse_generation_name(n) or n in live.values()]
    return shown, frozenset(live), False


def _preview(document: str | None) -> str:
    return (document or "")[:SECTION_PREVIEW_CHARS]


def _rows_of(got: Dict[str, Any]) -> List[Dict[str, Any]]:
    ids, metas = got.get("ids") or [], got.get("metadatas") or []
    return [{"id": rid, "metadata": (metas[i] if i < len(metas) else None) or {}} for i, rid in enumerate(ids)]


async def _scan_collection(
    client: Any, name: str, readable: Callable[[list], Awaitable[list]]
) -> Tuple[List[Dict[str, Any]], bool, bool]:
    """``(readable records, cut short by the readable cap, raw budget ran out)`` of one collection.

    The permission filter runs on each raw window and the cap counts what survives it, so a hidden first window
    never hides a readable record behind it. The scan stops at ``GRAPH_SCAN_LIMIT`` readable records, at the end of
    the collection, or at ``GRAPH_RAW_SCAN_BUDGET`` raw records; the last is reported apart from the other two.
    """
    collection = await client.get_collection(name)
    kept: List[Dict[str, Any]] = []
    raw = 0
    pages = iter_collection_pages(
        collection.get, page_size=SCAN_BATCH, max_rows=GRAPH_RAW_SCAN_BUDGET, include=["metadatas"]
    )
    async for page in pages:
        window = _rows_of(page)
        kept.extend(await readable(window))
        raw += len(window)
        if len(window) < SCAN_BATCH and raw < GRAPH_RAW_SCAN_BUDGET:  # the collection ended
            return kept[:GRAPH_SCAN_LIMIT], len(kept) > GRAPH_SCAN_LIMIT, False
        if len(kept) >= GRAPH_SCAN_LIMIT:
            return kept[:GRAPH_SCAN_LIMIT], len(kept) > GRAPH_SCAN_LIMIT or await collection.count() > raw, False
    if raw < GRAPH_RAW_SCAN_BUDGET:  # the collection ended on an empty page
        return kept, False, False
    return kept, False, await collection.count() > raw


async def _previews(client: Any, picked: List[Tuple[str, str]]) -> Dict[Tuple[str, str], str]:
    """The preview text of each ``(collection, id)`` on the page; a failed collection read has none (id fallback)."""
    out: Dict[Tuple[str, str], str] = {}
    for name in sorted({n for n, _ in picked}):
        ids = [rid for n, rid in picked if n == name]
        try:
            got = await (await client.get_collection(name)).get(ids=ids, include=["documents"])
        except Exception as exc:  # one collection's preview must not drop the healthy sections
            logger.warning("Graph preview of collection %s unavailable: %s", name, exc)
            continue
        docs = got.get("documents") or []
        out.update(
            {(name, rid): _preview(docs[i] if i < len(docs) else None) for i, rid in enumerate(got.get("ids") or [])}
        )
    return out


SUMMARY_COLLECTION = "knowledge_summaries"


async def _readable_rows(
    section: BucketSection, name: str, scanned: list, viewer: Viewer, manager, kb, decided: Dict[str, bool]
) -> list:
    """The scanned rows the viewer may read. A summary derives from its source fact and is judged by that fact."""
    if name != SUMMARY_COLLECTION:
        return await visible_records(section.access, name, scanned, viewer, manager, decided)
    if kb is None:
        return []  # no way to resolve the source fact: fail closed
    resolved = await resolve_sources(
        scanned, kb, lambda r: r["metadata"].get("document_id"), withhold_quarantined_source=True
    )
    by_id = {row["id"]: row for row, _ in resolved}
    judged = [{"id": row["id"], "metadata": source} for row, source in resolved]
    seen = await visible_records(section.access, name, judged, viewer, manager, decided)
    return [by_id[r["id"]] for r in seen]


class SectionScan(NamedTuple):
    """What reading one section's collections produced: its readable rows and how the scan ended."""

    rows: list
    truncated: bool = False  # the readable cap cut a collection short
    exhausted: bool = False  # the raw budget ended before a readable record or the end of data
    failed: bool = False  # a collection could not be read, so rows and total are incomplete


async def _section_rows(
    client: Any,
    section: BucketSection,
    names: List[str],
    viewer: Viewer,
    manager,
    kb: Any = None,
    moved: frozenset = frozenset(),
) -> SectionScan:
    """Every record of the section's collections the viewer may read, sorted, and how each scan ended."""
    rows: List[Tuple[str, str, Dict[str, Any]]] = []
    truncated = exhausted = failed = False
    for name in names:
        decided: Dict[str, bool] = {}  # code-source decisions of this scan, shared by its windows

        async def readable(window: list, name: str = name, decided: Dict[str, bool] = decided) -> list:
            if name == LEGACY_COLLECTION:  # a moved source's rows there are its old ones (#24434)
                window = [r for r in window if r["metadata"].get("source_id") not in moved]
            return await _readable_rows(section, name, window, viewer, manager, kb, decided)

        try:
            seen, cut, spent = await _scan_collection(client, name, readable)
        except Exception as exc:  # one broken collection must not hide the other sections, nor look empty
            logger.warning("Graph section %s: collection %s unreadable: %s", section.key, name, exc)
            failed = True
            continue
        truncated, exhausted = truncated or cut, exhausted or spent
        rows.extend((name, r["id"], r["metadata"]) for r in seen)
    return SectionScan(sorted(rows, key=lambda r: (r[0], r[1])), truncated, exhausted, failed)


def _nodes_of(section: BucketSection, page: List[Tuple[str, str, Dict[str, Any]]], previews: Dict) -> tuple:
    nodes, edges = [], []
    for name, rid, meta in page:
        node_id = f"bucket:{name}:{rid}"
        preview = previews.get((name, rid), "")
        nodes.append(
            {
                "id": node_id,
                "name": preview or rid,
                "type": "bucket_record",
                "section": section.key,
                "collection": name,
                "metadata": meta,
            }
        )
        edges.append({"from": f"section:{section.key}", "to": node_id, "type": "contains", "strength": 1.0})
    return nodes, edges


async def _emit_section(
    client: Any, viewer: Viewer, section: BucketSection, scan: SectionScan, limit: int, offset: int
):
    """``(nodes, edges, report)`` of one section: its page of record nodes, the section node and its totals."""
    rows = scan.rows
    total = None if scan.failed else len(rows)  # one value for the node and the report
    page = rows[offset : offset + max(limit, 0)]
    record_page(viewer, section.access, page)
    previews = await _previews(client, [(n, i) for n, i, _ in page]) if page else {}
    nodes, edges = _nodes_of(section, page, previews)
    nodes.append(
        {
            "id": f"section:{section.key}",
            "name": section.label,
            "type": "section",
            "section": section.key,
            "metadata": {"total": total},
        }
    )
    entry = section_report(
        section.key, section.label, total, len(page), offset, scan.truncated, scan.exhausted, scan.failed
    )
    return nodes, edges, entry


async def build_bucket_sections(
    client: Any,
    viewer: Viewer,
    ownership_manager: Any,
    limit: int = SECTION_SAMPLE_LIMIT,
    offset: int = 0,
    kb: Any = None,
) -> Dict[str, Any]:
    """Section nodes, record nodes, edges and the per-section visible total vs returned report.

    Permission first, then count and page: ``total`` is what the viewer may read, ``offset``/``limit``
    page that set in a stable order (collection, id).
    """
    nodes: List[Dict[str, Any]] = []
    edges: List[Dict[str, Any]] = []
    report: List[Dict[str, Any]] = []
    unmapped: List[str] = []
    by_section: Dict[str, List[str]] = {}
    names, moved, code_unreadable = await _shown_code_indexes(
        client, _collection_names(await client.list_collections())
    )
    for name in names:
        section = _section_in(name, kb)
        if section is None:
            if not is_accounted_for(name):
                unmapped.append(name)
            continue
        if section.access != TENANT_ADMIN or viewer.admin_read:
            by_section.setdefault(section.key, []).append(name)
    for section in (s for s in BUCKET_SECTIONS if s.key in by_section):
        members = by_section[section.key]
        scan = await _section_rows(client, section, members, viewer, ownership_manager, kb, moved)
        rows = scan.rows
        if not rows and not (scan.truncated or scan.exhausted or scan.failed):
            continue
        new_nodes, new_edges, entry = await _emit_section(client, viewer, section, scan, limit, offset)
        nodes.extend(new_nodes)
        edges.extend(new_edges)
        report.append(entry)
    built = {"nodes": nodes, "edges": edges, "sections": report, "unmapped": unmapped}
    if code_unreadable:
        mark_section_failed(built, CODE_SECTION_KEY)
    return built


def attach_section_nodes(
    built: Dict[str, Any], key: str, nodes: List[Dict], edges: List[Dict], total_share: int | None = None
) -> None:
    """Fold extra nodes into section ``key`` of a ``build_bucket_sections`` result (#20945).

    The section is the registry's, so its key and label stay defined once; when no collection fed it,
    it is created here. The report's returned grows by the nodes added (they sit on page one); its total grows
    by ``total_share`` (default: the nodes added), so a later page, which adds none, still reports the full total.
    """
    section = next(s for s in BUCKET_SECTIONS if s.key == key)
    node_id = f"section:{key}"
    if not any(n["id"] == node_id for n in built["nodes"]):
        built["nodes"].append(
            {"id": node_id, "name": section.label, "type": "section", "section": key, "metadata": {"total": 0}}
        )
        built["sections"].append(section_report(key, section.label, 0, 0))
        order = [s.key for s in BUCKET_SECTIONS]
        built["sections"].sort(key=lambda r: order.index(r["key"]))
    built["nodes"][0:0] = nodes
    built["edges"][0:0] = edges
    meta = next(n for n in built["nodes"] if n["id"] == node_id)["metadata"]
    entry = next(r for r in built["sections"] if r["key"] == key)
    for counted in (meta, entry):  # a failed section has no known total to grow
        if counted["total"] is not None:
            counted["total"] += len(nodes) if total_share is None else total_share
    entry["returned"] += len(nodes)


def mark_section_failed(built: Dict[str, Any], key: str) -> None:
    """Report section ``key`` of a built result as unreadable: its total is unknown, not zero."""
    attach_section_nodes(built, key, [], [])  # creates the section when nothing fed it
    meta = next(n for n in built["nodes"] if n["id"] == f"section:{key}")["metadata"]
    entry = next(r for r in built["sections"] if r["key"] == key)
    meta["total"] = entry["total"] = None
    entry["failed"] = entry["limited"] = True


def section_report(
    key: str,
    label: str,
    total: int | None,
    returned: int,
    offset: int = 0,
    truncated: bool = False,
    budget_exhausted: bool = False,
    failed: bool = False,
) -> Dict[str, Any]:
    """Visible total vs this page; ``limited`` is true while records remain past the page (the UI notice).

    ``truncated`` means the scan cap cut the listing short, so ``total`` is a lower bound; ``budget_exhausted``
    that the per-request scan budget ended first (distinct from "more results exist"); ``failed`` that the
    source could not be read, which is not the same as holding nothing.
    """
    unknown = total is None
    return {
        "key": key,
        "label": label,
        "total": total,
        "returned": returned,
        "limited": unknown or truncated or budget_exhausted or offset + returned < total,
        "truncated": truncated,
        "budget_exhausted": budget_exhausted,
        "failed": failed,
    }
