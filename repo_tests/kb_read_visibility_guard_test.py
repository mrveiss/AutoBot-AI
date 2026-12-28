# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every production read of knowledge-base facts applies the ownership filter, or is a
known, tracked exception (#16667; umbrella #16654).

**What counts as a read.** A call ``<receiver>.<method>(...)`` where ``method`` is one of
:data:`READ_METHODS` -- the KB primitives that return fact content (``search``,
``get_fact``, ``get_all_facts`` and the tag, category, collection, metadata and relation
readers) -- on a receiver the codebase uses for the knowledge base (:data:`KB_RECEIVERS`),
or ``advanced_search`` on a RAG receiver (:data:`RAG_RECEIVERS`). It is checked at the call
site, in the innermost enclosing function, not at the route: a route usually reaches the
knowledge base several service layers down, and a per-route rule would miss every one.

**Raw ChromaDB reads (#16667).** A Chroma-style ``.query``/``.get``/``.peek`` on a
collection-named receiver also counts, when the receiver is the KB's own collection handle
(:data:`KB_HANDLE_SUFFIXES`, anywhere -- directly, through a local assigned from one, or behind
``asyncio.to_thread``) or the call sits in :data:`KB_CONTENT_MODULES`, the
modules whose collections hold KB facts, summaries, cached RAG results or vector chunks. That is
how the raw explorer and the summary routes bypassed fact visibility (#16666, #16694).

**What counts as filtering.** The enclosing function (anywhere in its body) calls one of :data:`FILTER_HELPERS`.

**Scope.** Git-tracked production Python under :data:`SCAN_ROOTS`; tests and scripts are excluded.

**Blind spots -- declared, not silent.** This detector cannot see: a KB method stored as a
bound method and called later (``HybridSearcher`` keeps ``self.search``); polymorphic
backend dispatch (``VectorSearchEngine`` backends); filters hidden in ``**kwargs``; the
infra MCP server's HTTP hop; reads that bypass the primitives through direct ``fact:*`` Redis
reads (the module-level readers :data:`READ_FUNCTIONS` -- ``fact_rows``, ``get_facts_page`` -- ARE seen, when
called with a KB receiver as the first argument; ones reached through another name or a non-receiver first
argument are not); raw ChromaDB reads on a KB-content collection outside :data:`KB_CONTENT_MODULES` that
reach it through a parameter or an attribute other than the KB's own handles (e.g.
``knowledge/vector_membership.py``'s ``vectorized_ids(collection)``; see :func:`_is_raw_kb_read`); receivers named
outside :data:`KB_RECEIVERS` -- including a bare ``self`` (the KB's own mixins calling a
sibling reader, e.g. ``FactsMixin.get_shared_facts``; ``self.advanced_search`` in the RAG
optimizer) and a call-result receiver (``self._get_hybrid_searcher().search(...)``); and
reads outside any function. Those are tracked on the #16654 sub-issues instead of detected
here.
"""

from __future__ import annotations

import ast
from functools import lru_cache
from pathlib import Path

from repo_tests._paths import repo_root
from repo_tests._reach import declare
from repo_tests.kb_read_visibility_allowlist import ALLOWLIST

from autobot_shared.ast_own_scope import owned_nodes, scope_nodes
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

REPO_ROOT = repo_root()
SCAN_ROOTS = ("autobot-backend/", "autobot_shared/", "autobot-infrastructure/shared/mcp/")
_SKIP_SUBSTRINGS = ("/tests/", "/scripts/")

READ_METHODS = frozenset(
    {
        "search",
        "get_fact",
        "get_all_facts",
        "list_facts_with_usage",
        "get_facts_by_tag",
        "search_facts_by_tags",
        "get_facts_in_category",
        "get_facts_in_collection",
        "export_collection",
        "search_by_metadata",
        "get_fact_relations",
        "traverse_relations",
        "hybrid_search",
        "basic_vector_search",
        "search_ctx",
    }
)
#: KB reads that are module-level functions taking the KB as their FIRST argument, not methods on it
#: (``knowledge.fact_aggregate.fact_rows``, ``knowledge.fact_stream.get_facts_page``): matched by bare name or
#: module attribute when that first argument is one of :data:`KB_RECEIVERS` (#17530).
READ_FUNCTIONS = frozenset({"fact_rows", "get_facts_page"})
KB_RECEIVERS = frozenset(
    {
        "kb",
        "self.kb",
        "knowledge_base",
        "self.knowledge_base",
        "kb_to_use",
        "self._kb",
        "ctx.worker.knowledge_base",
        "kb_manager",
        "kb_service",
        "self.kb_adapter",
        "self.knowledge_base_adapter",
    }
)
RAG_METHODS = frozenset({"advanced_search", "cross_modal_search"})
RAG_RECEIVERS = frozenset(
    {"rag_service", "self.rag_service", "self.rag", "self._rag", "self.optimizer", "optimizer", "self._rag_service"}
)
RAG_RECEIVERS |= {"search_engine"}  # cross_modal_search's callers (#16654)
FILTER_HELPERS = frozenset(
    {
        "filter_search_results_by_permission",
        "augment_search_request_with_permissions",
        "build_chromadb_permission_filter",
        "check_access",
        "can_read_fact",
        "can_read_fact_as_person",  # can_read_fact without the admin bypass: a strict subset of it (#16654)
        "can_write_fact",  # owner-or-admin: a strict subset of who can_read_fact allows (#18184)
        "filter_accessible_facts",
        "get_all_accessible_facts",
        # #16664: the principal-aware wrappers over filter_search_results_by_permission /
        # filter_non_private_results (SYSTEM_SCOPE); RAG legs call them, never a second filter.
        "filter_for_principal",
        "filter_ranked",
        # #16665: the API-caller and identified-user adapters over filter_for_principal.
        "filter_for_caller",
        "filter_for_user_id",
        "visible_to_caller",  # api/knowledge_mcp_reads.py: one of the two above, by how the caller signed in
        # #19280: api/knowledge_search.py: filter_search_results_by_permission, then drop_stale -- no second filter.
        "_readable_fresh",
    }
)

RAW_READ_METHODS = frozenset({"get", "query", "peek"})
#: The KB's own ChromaDB handles, as dotted receiver suffixes (``knowledge/base.py``). A raw read through
#: one -- directly, through a local assigned from one, or behind ``asyncio.to_thread`` -- is a KB read anywhere.
KB_HANDLE_SUFFIXES = (".chroma_collection", "._async_chroma_collection", "vector_store._collection")
#: Modules whose ChromaDB collections hold KB content (classified 2026-09-14 for #16667: of 66
#: functions with a raw collection read, 17 sit here; the others read code analytics, agent
#: memory, LLC or synthetic benchmark collections). ``ownership_reassign`` also reads the
#: verbatim and trajectory stores; that function is classified on its own. Not KB content today,
#: so not listed: ``lineage_service``'s ``kb_entity_history`` (no production writer) and the
#: ephemeral benchmark collections.
KB_CONTENT_MODULES = frozenset(
    {
        "autobot-backend/api/knowledge_chroma.py",  # the raw explorer: any collection, by name
        "autobot-backend/api/knowledge_maintenance.py",
        "autobot-backend/api/knowledge_vectorization.py",  # reindex chunks of the KB collection
        "autobot-backend/knowledge/summary_search.py",  # knowledge_summaries
        "autobot-backend/knowledge/vector_repair.py",
        "autobot-backend/memory/ownership_reassign.py",
        "autobot-backend/services/semantic_query_cache.py",  # cached RAG answers
        "autobot-backend/services/topic_retrieval_cache.py",  # cached RAG chunks
    }
)

#: A floor on what the scan FOUND, not a census: fewer reads than this means a receiver or
#: method was renamed, and the guard would otherwise pass vacuously. The floor on what it
#: examined is :data:`REACH`.
MIN_READS_FOUND = 40

#: The recorded number of unfiltered KB reads the detector FINDS, keyed ``(file, function)``.
#: THIS RATCHET TURNS BOTH WAYS, like ``credential_vault_resolution_ratchet_test.py``'s
#: TRACKED_GAP ceiling. Lower it whenever a read starts filtering. Raise it only when a new
#: read is filed with its own classified ALLOWLIST entry in the same change, or when the
#: detector is deliberately widened, re-measured and re-frozen per
#: ``docs/developer/RATCHET_BASELINES.md``.
#:
#: It lives here, not beside ALLOWLIST (#16667). The old ``len(ALLOWLIST) == MAX_ALLOWLISTED``
#: check compared the list with a number stored next to it, so both could rise together
#: and the check would still pass. This number is checked against what the scan detects.
#: Re-frozen 84 -> 101 in #16667 part 3: the detector widened to raw ChromaDB reads, and the
#: 17 it newly sees are each classified in ALLOWLIST. That is a measured expansion, not new debt.
#: Then 101 -> 103: the review widened it to reads behind ``asyncio.to_thread`` and through a local
#: aliasing a KB handle (``SearchMixin._query_chromadb``, ``FactsMixin._find_duplicate``; both IMPL).
#: Then 103 -> 97 (#16691, #16706): several routes reclassified from TRACKED_GAP to SCOPED once
#: their admin gate or caller-independent filter was confirmed -- a measured shrink, not new debt.
#: Then 97 -> 94 (#16665): merging the ai-stack/RAG visibility fix in removed the three
#: TRACKED_GAP entries it closed (knowledge_ai_stack.py's two search paths and
#: knowledge_rag.py's advanced_search) -- a measured shrink, not new debt.
#: Then 94 -> 92 (#16665/#16654/#16745): ai_stack_integration.py's ``chat`` and
#: ``rag_query`` now filter their KB-derived context through
#: filter_search_results_by_permission (no admin bypass), so the scan marks both
#: filtered and their _SCOPED_ADMIN_ROUTER allowlist entries are removed -- the
#: admin gate alone was ruled insufficient for a chat/RAG synthesis path.
#: Then 92 -> 94 (#16716+#16908 consolidation, merging current main): the merge alone
#: brought in #16927's orphan-repair feature, whose two KnowledgeFactRepairer reads
#: (services/orphan_repair_types.py) are unfiltered but reachable only behind
#: api/admin_orphan_repair.py's router-level admin/superadmin gate -- classified
#: ADMIN_ONLY, not TRACKED_GAP. #16908 itself is a net-zero here: it deletes
#: knowledge_ai_stack.py's _search_local_knowledge_base/search(), but #16716 had
#: already filtered that read (no allowlist entry), so removing it changes nothing
#: this scan counts.
#: Then 95 -> 96 (#17546): the watch folder learned to remove a deleted file's document,
#: and that removal resolves a file_path to fact ids through search_by_metadata. It is
#: classified NOT_USER_FACING rather than filtered -- see _WATCH_RECONCILE in the
#: allowlist for why a visibility filter would make a reconciliation delete *wrong*,
#: not safer.
#: Then 94 -> 87 (#16664 slice 1): ``advanced_search`` takes a required ``principal`` and filters every
#: leg itself. The detector was deliberately widened in two places -- an ``advanced_search(...)`` call
#: with a ``principal=`` keyword counts as filtered (agentic_search x2, cag_service, graph_rag_service,
#: knowledge/service.py), and ``filter_for_principal`` / ``filter_ranked`` are filter helpers (RAGService's
#: optimizer and fallback legs). That removes 7 entries -- a measured shrink, not new debt. The new
#: population was derived a second way (an independent AST pass over the 94 recorded keys) and the sets
#: compared: the symmetric difference is exactly those 7 keys. See RATCHET_BASELINES.md section 3-5.
#: Then 87 -> 86 (#18944, #16664 slice 2): ``advanced_knowledge_search`` took a required ``principal`` and now
#: reads through ``search_visible`` (``filter_ranked``), so it is no longer an unfiltered ``optimizer.advanced_search``.
#: No detector change. The optimizer's context path moved to ``rag_optimizer_context.py`` and the synthesis and
#: lessons legs to ``services/rag_derived_context.py``; neither holds a detected read. The live set was compared
#: before and after over every changed file: the only difference is that one key.
#: Then 86 -> 87 (#19216): the system-knowledge import's ``_adopt_duplicate`` reads the matched fact's
#: metadata only, from a job with no user, and returns an id and status (classified NOT_USER_FACING).
#: Then 87 -> 71 (#16665): the MCP knowledge routes, chat citations, the async chat workflow, the grounded agent and claim
#: verifier, the agent KB tools, the KB librarian, the agent diary and the essential story now filter through
#: ``filter_for_caller`` / ``filter_for_user_id`` (adapters over ``filter_for_principal``, so not a second filter).
#: 16 entries removed; no detector change beyond adding those two names to FILTER_HELPERS.
#: Then 71 -> 64 (#16665): the agent context/research routes, the knowledge-retrieval agent, chat knowledge search, the
#: research planner's skip-known read and the KB search task handler filter through ``filter_for_user_id``.
#: Then 64 -> 65 (#16665, train-85f): ``knowledge/summary_visibility._source_metadata`` reads the source fact's
#: metadata to make the visibility decision itself; classified SCOPED.
#: Then 65 -> 64 (#16665, #19644): ``/ai-stack/knowledge/search`` scopes its local hits to the caller, so the scan
#: marks it filtered and its _SCOPED_ADMIN_ROUTER allowlist entry is removed.
#: Then 64 -> 66 (#19647): the backup's vector read and the restore's existence check, both NOT_USER_FACING.
#: Then 66 -> 67 (#20028): the sync's pre-delete check of a replaced fact, NOT_USER_FACING.
#: Then 67 -> 71 (#17530): the detector widened to the module-level readers ``fact_rows`` and ``get_facts_page``
#: (READ_FUNCTIONS), which the Knowledge Manage endpoints use and the method-only rule could not see. Live set
#: measured before and after by the detector's logic over every call site (``git grep`` of both names): the only
#: difference is four new keys, all in ``api/knowledge.py`` and all behind ``Depends(check_admin_permission)``,
#: classified _SCOPED_ADMIN_ROUTER: ``get_knowledge_categories``, ``get_knowledge_entries``, ``get_detailed_stats``,
#: ``get_man_pages_summary``. A measured widening, not new debt.
#: Then 70 -> 72 (#20028): knowledge_sync_removal_proposals live_fact_ids and _remove_one, both NOT_USER_FACING.
#: Then 73 (#22384, _set_mark, NOT_USER_FACING); 71 (#16654: the GPU search and claim classifier filter); 69 (man-page, hybrid).
UNFILTERED_READ_CEILING = 69

_REASON_PREFIXES = ("TRACKED_GAP #", "SCOPED: ", "NOT_USER_FACING: ", "IMPL: ", "ADMIN_ONLY: ")
_NESTED = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _is_production(rel: str) -> bool:
    name = Path(rel).name
    return (
        rel.startswith(SCAN_ROOTS)
        and rel.endswith(".py")
        and not name.startswith("test_")
        and not name.endswith("_test.py")
        and name != "conftest.py"
        and not any(skip in rel for skip in _SKIP_SUBSTRINGS)
    )


def _production_files(root: Path) -> list[str]:
    """Tracked production Python under :data:`SCAN_ROOTS` -- this guard's population."""
    try:
        tracked = tracked_paths(root, "*.py")
    except EmptyEnumeration:
        return []  # an empty tree: REACH's floor raises the typed refusal instead (_reach.declare)
    return [rel for rel in tracked if _is_production(rel)]


#: Production files by this guard's own filter (the floor is computed from the base commit, #19676).
#: `growth=250` absorbs ordinary additions, since most feature work adds production modules. That
#: band cannot see a small root vanish, so `test_every_scan_root_is_reached` checks each root
#: separately. `skips=0`: every discovered file is parsed, and an unparseable one fails the
#: scan loudly.
REACH = declare(
    "kb-read-visibility-production-sweep",
    discover=_production_files,
    growth=250,
    skips=0,
    what="production python files",
    # The scope as DATA (#17844). This declaration was the named instance: `what=` said
    # "production python files" unqualified while the docstring at :26 said the truth, and a
    # reach report reads the machine-readable string. Seven guards claimed that same phrase over
    # floors spanning 2555..3247 -- the spread is legitimate scoping and was invisible.
    roots=SCAN_ROOTS,
)


def _dotted(node: ast.AST) -> str | None:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _own_calls(func: ast.AST) -> list[ast.Call]:
    """Calls in *func*'s header and body, lambdas included -- a nested def's are attributed to that def."""
    return [node for node in owned_nodes(func, enter=(ast.Lambda,)) if isinstance(node, ast.Call)]


def _called_name(call: ast.Call) -> str | None:
    return call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", None)


#: Calls that run their first argument on a worker thread: ``asyncio.to_thread(kb.get_fact, fid)``
#: is a ``kb.get_fact`` read (#16670 moved the synchronous ``get_fact`` behind it).
THREAD_OFFLOADS = frozenset({"asyncio.to_thread", "to_thread"})
#: Retry runners that call their first argument: ``RetryMechanism(p).execute_async(kb.search, q)`` is a
#: ``kb.search`` read (#21799 moved the NPU CPU fallback's search behind it). The receiver is a call
#: result, so these match by method name, not dotted path.
RETRY_RUNNERS = frozenset({"execute_async"})
#: The one Chroma pager's entry points call their first argument page by page: ``gather_pages(collection.get, ...)``
#: is a ``collection.get`` read, classified like the call it replaced (#23426).
PAGING_RUNNERS = frozenset({"gather_pages", "iter_collection_pages", "iter_collection_pages_sync", "fold_pages"})


def _runs_first_argument(call: ast.Call) -> bool:
    """True when *call* hands its first argument to a runner (thread offload, retry runner or pager) to be called."""
    runner = _dotted(call.func) in THREAD_OFFLOADS or _called_name(call) in RETRY_RUNNERS | PAGING_RUNNERS
    return runner and bool(call.args)


def _is_kb_read(call: ast.Call) -> bool:
    func, args = call.func, call.args
    if _runs_first_argument(call):
        func, args = args[0], args[1:]
    if isinstance(func, ast.Attribute):
        receiver, method = _dotted(func.value), func.attr
        if method in READ_METHODS and receiver in KB_RECEIVERS:
            return True
        if method in RAG_METHODS and receiver in RAG_RECEIVERS:
            return True
    return _called_function_name(func) in READ_FUNCTIONS and bool(args) and _dotted(args[0]) in KB_RECEIVERS


def _called_function_name(func: ast.AST) -> str | None:
    """The name of a bare ``fact_rows(...)`` or module-attribute ``fact_aggregate.fact_rows(...)`` callee."""
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)


def _is_principal_scoped_rag_call(call: ast.Call) -> bool:
    """An ``advanced_search(...)`` passing ``principal=``: RAGService filters every leg for it (#16664).

    A call-level rule, unlike FILTER_HELPERS' function-level one: the caller does no filtering of its
    own, the service it calls does. It reads the keyword, not its value, so ``principal=None`` is
    seen as scoped -- the service raises on it before any read (``require_kb_principal``).
    """
    return (
        isinstance(call.func, ast.Attribute)
        and call.func.attr in RAG_METHODS
        and any(kw.arg == "principal" for kw in call.keywords)
    )


def _is_kb_handle(receiver: str) -> bool:
    return "." in receiver and receiver.endswith(KB_HANDLE_SUFFIXES)


def _handle_aliases(func: ast.AST) -> frozenset[str]:
    """Locals assigned from a KB handle in *func*'s own body (``c = self.vector_store._collection``)."""
    names = set()
    for node in scope_nodes(func):
        if isinstance(node, ast.Assign) and _is_kb_handle(_dotted(node.value) or ""):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
    return frozenset(names)


def _is_raw_kb_read(call: ast.Call, rel: str, aliases: frozenset[str] = frozenset()) -> bool:
    """A Chroma-style raw read on a KB-content collection (see the module docstring).

    ``asyncio.to_thread(<collection>.<read>, ...)`` counts as the read it offloads. A positional
    string is not excluded: ChromaDB's ``get`` takes ``ids`` positionally.
    """
    func = call.args[0] if _runs_first_argument(call) else call.func
    if not isinstance(func, ast.Attribute) or func.attr not in RAW_READ_METHODS:
        return False
    receiver = _dotted(func.value) or ""
    if receiver in aliases:
        return True  # an alias of a KB handle is the KB collection, whatever the local is called
    if not receiver.rsplit(".", 1)[-1].lower().endswith("collection"):
        return False
    return _is_kb_handle(receiver) or rel in KB_CONTENT_MODULES


def kb_reads(source: str, rel: str = "") -> list[tuple[str, int, bool]]:
    """``(enclosing qualname, line, filtered)`` for every KB read in *source* (at repo path *rel*)."""
    reads: list[tuple[str, int, bool]] = []

    def visit(node: ast.AST, qual: str) -> None:
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, _NESTED):
                visit(child, qual)  # a def under if / try / with
                continue
            name = f"{qual}.{child.name}" if qual else child.name
            if not isinstance(child, ast.ClassDef):
                filtered = any(_called_name(c) in FILTER_HELPERS for c in ast.walk(child) if isinstance(c, ast.Call))
                aliases = _handle_aliases(child)
                reads.extend(
                    (name, c.lineno, filtered or _is_principal_scoped_rag_call(c))
                    for c in _own_calls(child)
                    if _is_kb_read(c) or _is_raw_kb_read(c, rel, aliases)
                )
            visit(child, name)

    visit(parse_cache.parse(source), "")
    return reads


@lru_cache(maxsize=1)
def _scan() -> tuple[dict[tuple[str, str], list[int]], int]:
    """``({(file, qualname): [line, ...]} for unfiltered reads, reads found)``."""
    unfiltered: dict[tuple[str, str], list[int]] = {}
    found = 0
    for rel in REACH.examined(REPO_ROOT):
        reads = kb_reads((REPO_ROOT / rel).read_text(encoding="utf-8"), rel)  # unparseable: fail loudly
        found += len(reads)
        for qual, line, filtered in reads:
            if not filtered:
                unfiltered.setdefault((rel, qual), []).append(line)
    return unfiltered, found


def test_the_scan_is_not_blind():
    _, found = _scan()
    assert found >= MIN_READS_FOUND, f"only {found} KB reads found -- did a receiver or method get renamed?"


def test_every_scan_root_is_reached():
    """REACH's band spans the whole population; a small root (4 infra MCP files) could vanish inside it."""
    examined = REACH.examined(REPO_ROOT)
    unreached = [root for root in SCAN_ROOTS if not any(rel.startswith(root) for rel in examined)]
    assert not unreached, f"no production file examined under {unreached} -- did a root move?"


def test_a_read_offloaded_to_a_thread_is_still_a_read():
    """Moving a sync read behind ``asyncio.to_thread`` must not hide it from the guard (#16670)."""
    src = "import asyncio\nasync def f(kb, fid):\n    return await asyncio.to_thread(kb.get_fact, fid)\n"
    assert kb_reads(src) == [("f", 3, False)]


def test_a_read_handed_to_the_retry_runner_is_still_a_read():
    """``RetryMechanism(p).execute_async(kb.search, q)`` runs ``kb.search``; the runner must not hide it (#21799)."""
    src = "async def f(kb, p, q):\n    return await RetryMechanism(p).execute_async(kb.search, q)\n"
    assert kb_reads(src) == [("f", 2, False)]


def test_a_paged_read_is_still_a_read_and_its_filter_still_counts():
    """``gather_pages(collection.get, ...)`` runs ``collection.get`` page by page; the pager must not hide it (#23426)."""
    rel = "autobot-backend/api/knowledge_chroma.py"
    read = "    rows = await gather_pages(collection.get, where=w)\n"
    assert kb_reads("async def f(collection):\n" + read, rel) == [("f", 2, False)]
    assert kb_reads("async def f(collection, p):\n" + read + "    return filter_for_principal(rows, p)\n", rel) == [
        ("f", 2, True)
    ]
    assert kb_reads("async def f(rows):\n    return await gather_pages(rows, where=w)\n", rel) == []


def test_every_unfiltered_kb_read_is_allowlisted():
    """The regression guard: a new read that skips the ownership filter fails here."""
    unfiltered, _ = _scan()
    unlisted = {key: lines for key, lines in unfiltered.items() if key not in ALLOWLIST}
    assert not unlisted, (
        "KB reads without the ownership filter (#16654) -- filter them through "
        "knowledge.search_filters / check_access, or add a classified entry to "
        f"repo_tests/kb_read_visibility_allowlist.py: {sorted(unlisted.items())}"
    )


def test_every_allowlist_entry_is_still_an_unfiltered_read():
    """Shrink-only: a path that starts filtering (or goes away) must leave the allowlist."""
    unfiltered, _ = _scan()
    stale = sorted(key for key in ALLOWLIST if key not in unfiltered)
    assert not stale, f"allowlist entries with no unfiltered read left -- delete them: {stale}"


def _ceiling_verdict(live: int, ceiling: int) -> str | None:
    """Message for the detected unfiltered-read count against its recorded ceiling, or None."""
    if live > ceiling:
        return (
            f"the scan detects {live} unfiltered KB reads, over the recorded ceiling of {ceiling}: "
            "filter the new read through knowledge.search_filters / check_access, or file it with a "
            "classified ALLOWLIST entry and raise UNFILTERED_READ_CEILING in the same change"
        )
    if live < ceiling:
        return (
            f"the scan detects {live} unfiltered KB reads, under the recorded ceiling of {ceiling}: "
            f"lower UNFILTERED_READ_CEILING to {live}; an unlowered ceiling re-licenses the reads just fixed"
        )
    return None


def test_the_detected_unfiltered_reads_sit_at_the_recorded_ceiling():
    """Checked against what the scan finds, not against ALLOWLIST's own length (#16667)."""
    unfiltered, _ = _scan()
    verdict = _ceiling_verdict(len(unfiltered), UNFILTERED_READ_CEILING)
    assert verdict is None, verdict


def test_the_ceiling_verdict_turns_both_ways():
    """Known cases: growth fails, an unlowered ceiling fails, and only equality passes."""
    assert "over the recorded ceiling" in _ceiling_verdict(85, 84)
    assert "lower UNFILTERED_READ_CEILING to 83" in _ceiling_verdict(83, 84)
    assert _ceiling_verdict(84, 84) is None


def test_every_allowlist_reason_is_classified():
    unclassified = sorted(key for key, reason in ALLOWLIST.items() if not reason.startswith(_REASON_PREFIXES))
    assert not unclassified, f"reasons must start with one of {_REASON_PREFIXES}: {unclassified}"


# --- the detector itself fires (synthetic mutations) --------------------------------


def test_an_unfiltered_kb_search_is_found():
    assert kb_reads("async def f(kb):\n    return await kb.search('q')\n") == [("f", 2, False)]


def test_a_function_that_filters_is_marked_filtered():
    source = (
        "async def f(kb, uid):\n"
        "    where = await augment_search_request_with_permissions('q', uid)\n"
        "    return await kb.search('q', filters=where)\n"
    )
    assert kb_reads(source) == [("f", 3, True)]


def test_a_method_read_is_keyed_by_class_and_method():
    source = "class A:\n    def g(self):\n        return self.knowledge_base.get_fact('x')\n"
    assert kb_reads(source) == [("A.g", 3, False)]


def test_a_nested_function_owns_its_read():
    source = "def outer(kb):\n    async def inner():\n        return await kb.get_all_facts()\n    return inner\n"
    assert kb_reads(source) == [("outer.inner", 3, False)]


def test_an_advanced_search_with_a_principal_keyword_is_filtered_and_without_one_is_not():
    """Contrast pair for the #16664 call-level rule: only the ``principal=`` keyword scopes the call."""
    scoped = "async def r(rag_service, p):\n    return await rag_service.advanced_search('q', principal=p)\n"
    bare = "async def r(rag_service, p):\n    return await rag_service.advanced_search('q', p)\n"
    assert kb_reads(scoped) == [("r", 2, True)]
    assert kb_reads(bare) == [("r", 2, False)]


def test_a_leg_that_filters_through_the_principal_helpers_is_marked_filtered():
    source = (
        "async def leg(self, p):\n"
        "    rows = await self.kb_adapter.search('q')\n"
        "    return await filter_ranked(rows, p, self._ownership_manager())\n"
    )
    assert kb_reads(source) == [("leg", 2, True)]


def test_a_bare_function_read_with_a_kb_receiver_is_found_and_other_first_arguments_are_not():
    """Control for READ_FUNCTIONS (#17530): ``fact_rows(kb)`` / ``mod.get_facts_page(kb, ...)`` are KB reads."""
    assert kb_reads("async def f(kb):\n    return await fact_rows(kb)\n") == [("f", 2, False)]
    assert kb_reads("async def f(kb_to_use):\n    return await agg.fact_rows(kb_to_use)\n") == [("f", 2, False)]
    assert kb_reads("async def f(kb):\n    return await get_facts_page(kb, 0, 10)\n") == [("f", 2, False)]
    assert kb_reads("async def f(kb):\n    return await asyncio.to_thread(fact_rows, kb)\n") == [("f", 2, False)]
    assert kb_reads("async def f(rows):\n    return await fact_rows(rows)\n") == []
    assert kb_reads("async def f():\n    return await fact_rows()\n") == []


def test_rag_reads_count_and_unrelated_search_calls_do_not():
    assert kb_reads("async def r(rag_service):\n    return await rag_service.advanced_search('q')\n") == [
        ("r", 2, False)
    ]
    assert kb_reads("def h(pattern):\n    return pattern.search('x')\n") == []


def test_a_raw_read_in_a_kb_content_module_is_found():
    """Known positive: the raw explorer's shape, a collection fetched by name and read."""
    source = "async def list_documents(name):\n    c = await client.get_collection(name)\n    return await collection.get(limit=5)\n"
    assert kb_reads(source, "autobot-backend/api/knowledge_chroma.py") == [("list_documents", 3, False)]


def test_a_raw_read_through_the_kb_handle_is_found_anywhere():
    source = "def dump(kb):\n    return kb.chroma_collection.get(include=['documents'])\n"
    assert kb_reads(source, "autobot-backend/anywhere/else.py") == [("dump", 2, False)]


def test_reads_outside_kb_content_and_non_collection_receivers_are_not_kb_reads():
    """Contrast: a code-analytics collection, and a non-collection ``.get`` inside a KB-content module."""
    outside = "def s(code_collection):\n    return code_collection.query(query_texts=['x'])\n"
    assert kb_reads(outside, "autobot-backend/api/analytics_code.py") == []
    assert kb_reads("def g(results):\n    return results.get('id')\n", "autobot-backend/api/knowledge_chroma.py") == []


def test_a_positional_ids_get_and_a_peek_are_reads():
    """ChromaDB's ``get`` takes ``ids`` positionally, and ``peek`` returns documents too."""
    src = "def g(collection):\n    a = collection.get('fact-id')\n    return collection.peek(3)\n"
    assert sorted(kb_reads(src, "autobot-backend/api/knowledge_chroma.py")) == [("g", 2, False), ("g", 3, False)]


def test_an_offloaded_read_through_a_local_kb_handle_is_found_anywhere():
    """The KB's own search shape: alias the vector store's collection, then query it on a worker thread."""
    src = (
        "import asyncio\nasync def q(self):\n    c = self.vector_store._collection\n"
        "    return await asyncio.to_thread(c.query, query_texts=['x'])\n"
    )
    assert kb_reads(src, "autobot-backend/knowledge/elsewhere.py") == [("q", 4, False)]


def test_a_read_in_a_defs_own_header_is_that_defs_read_and_only_its():
    assert kb_reads("def f(kb, facts=kb.search('q')):\n    return facts\n") == [("f", 1, False)]
    assert kb_reads("@cached(kb.search('q'))\ndef f():\n    pass\n") == [("f", 1, False)]
    nested = "def f(kb):\n    def g(q=kb.search('q')):\n        pass\n"
    assert kb_reads(nested) == [("f.g", 2, False)]


def test_a_def_under_a_compound_statement_is_still_judged():
    assert kb_reads("if X:\n    def f(kb):\n        return kb.search('q')\n") == [("f", 3, False)]
