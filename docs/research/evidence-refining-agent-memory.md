# Evidence-refining agent memory: consolidation, triage, standing-question documents

**Date:** 2026-12-18 · AutoBot base: `origin/main@bec776be6c`
**Source:** an external, MIT-licensed, self-hostable agent-memory server (Python API, very active, widely adopted, with a commercial hosted tier). Its name, vendor, authors and repo URL are withheld under the no-external-names rule for committed docs; the URL was supplied in-session. Star counts and dates are omitted because they would identify it.
**Method:** read-only remote reads of the README, the full git tree, and the engine's fusion, recall-boost, consolidation-triage, consolidation-prompt and document-refresh modules. Nothing was cloned or executed. The source's own agent-instruction files were not opened. The AutoBot side was read with `git grep` plus file reads, and the key claims were spot-checked.

## Phase 1: what the reference work does

### What It Is
A memory server with three operations: **retain** (an LLM extracts facts, entities, time and relations from input), **recall** (four retrieval arms fused and reranked) and **reflect** (an agentic loop that reasons over memories). Its distinguishing idea is that memory *learns*. Raw facts are consolidated in the background into **observations**: deduplicated beliefs that carry exact supporting quotes and a source count, and are refined rather than overwritten. **Standing-question documents** are rewritten in the background and read with no LLM call.

### Architecture & Key Patterns
- One API server over Postgres + pgvector; isolated memory **banks** (one per user, agent or project); config layered global → tenant → bank.
- Memory types: world facts, the agent's own experiences, observations, standing-question documents.
- Background maintenance runs on database-backed queues: consolidation, graph and entity maintenance, scheduled document refresh. An admin CLI repairs stuck operations.
- Small local models answer typed judgments in place of free-text LLM calls (a decision model, a reranker, an embedder).
- An LLM-client wrapper recalls before each call and retains after it; a per-bank MCP endpoint is also provided.

### Notable Implementation Details
- **Fusion:** each arm (semantic, BM25, graph, temporal) is capped *before* RRF, so one over-expanding arm cannot crowd out the others. When several arms find the same item, each arm's score fields are merged, so the reranker's temporal boost sees every arm's signal.
- **Two-stage boost:** a boosted arm is promoted in *rank space* before the pre-rerank cut, and a small additive bump is applied after the cross-encoder (skipped when reranking is a passthrough).
- **Consolidation triage:** before the LLM consolidates a fact, a small model judges it against the top-10 candidate observations: *restates* / *new* / *changes* / *chatter*. Only *restates* (attach as evidence) and *chatter* (drop) are settled without the LLM, and only when repeated answers agree. Fixed confidence thresholds were abandoned because they had to be retuned per model. The small model never writes observation text.
- **Document refresh:** a refresh is either a full rewrite or structured edits to the existing document. A fallback from edits to a full rewrite records a typed reason (no baseline, question changed, document unreadable, edits failed, grounding gone). There is a dry-run preview and a kept trace for unattended refreshes.
- **Write-time scrubbing:** an opt-in per-bank scan of every write for secrets and PII, which redacts or blocks.

### Strengths
- Careful, well-commented retrieval fusion.
- Consolidation is evidence-based and refining, not destructive.
- Cost-aware: easy judgments never reach the LLM.
- Unattended background work explains itself.

### Weaknesses / Limitations
- Very large single modules (the core engine is one file of over a megabyte).
- Schema churn: 130 migrations, including repeated repairs and backsweeps of the same concept.
- One dominant maintainer.
- One LLM extraction call per write.
- A cloud-first default path.

### Visible vs Hidden Metrics
- **Visible:** a strong long-term-memory benchmark claim (partly independently reproduced), broad provider and framework coverage, a two-line integration.
- **Hidden:** a second database beside ours, an LLM cost per write plus background spend, a fast-moving schema, internals too large to borrow from, maintainer concentration.
- **Weighing:** the transferable value is the *patterns*, not the code or the service.

## Phase 2: comparison with AutoBot

### What We Can Adopt
| # | Pattern | AutoBot home | Already-exists audit | Benefit / hidden cost | Verdict | Effort | Issue |
|---|---|---|---|---|---|---|---|
| A1 | Wire write-time contradiction invalidation | `services/fact_extraction_service.py:167` → `services/temporal_invalidation_service.py:803` | Built; **no production importer** (only tests); only the scan detector runs (`services/knowledge/contradiction_detector.py:90`) | Contradictions handled at write / scope wiring | adopt (finish existing work) | moderate | #23320 |
| A2 | Refine facts into evidence-carrying beliefs (quotes, source count, history, world/experience type) | `knowledge/facts.py:1409` `consolidate_facts` | Delete-only; only `access_count` (`facts.py:287`); history unfed (#18079) | Memory stops drifting / a projection store; fact changes stay approval-gated | adopt | significant | #23321 |
| A3 | Agreement-gated pre-LLM triage of incoming facts | ahead of A2 | Exact-hash dedup only (`facts.py:561`); classifiers are rule-based (`intent_classifier.py:159`) | Fewer LLM calls / a pinned local model | adopt-with-conditions | significant | #23322 |
| A4 | Standing-question documents with full/edit refresh, typed fallback reasons, dry run, trace | `memory/essential_story.py:245` | A rebuilt top-facts summary only | No-LLM boot context / background refresh cost | adopt-with-conditions (extend, don't fork) | moderate | #23323 |
| A5 | Per-arm candidate budget + rank-space boost | `knowledge/search_components/hybrid_search.py:188-191` | RRF k=60 and per-view provenance exist; arms capped at the final `limit`; no per-arm weight | Recall when one arm floods / small | adopt | trivial | #23325 |
| A6 | Graph and temporal as fusion arms | `hybrid_search.py`, `services/graph_rag_service.py:205`, `knowledge/temporal_search.py:48` | Two arms; graph runs sequentially; no time filter | Entity/time questions / latency | adopt-with-conditions (classifier-gated) | moderate | #23326 |
| A7 | Scrubbing at every memory write, per-scope redact-vs-block | `memory/verbatim_store.py`, `autobot_memory_graph/*` | The KB checkpoint exists (`knowledge/ingest_sanitize.py:99`); these writers rely on upstream scrubbing; the policy is global | Secrets never stored / config surface | adopt (same class as #17649) | moderate | #17649 |

### Rejected by hidden metrics
- Adopting the code or running it as a service: a second database, schema churn, oversized modules.
- Subscription-OAuth LLM providers: auth surface, and conflicts with the secrets-manager rule.
- Per-bank reasoning "disposition" knobs: `services/personality_service.py:48` already covers persona.

### What We Already Do Better
- **Isolation:** `autobot_memory_graph/owner_scope.py` requires an `OwnerScope` with no admin bypass, enforced in both the store query and Python; KB `ScopeLevel` has five levels.
- **Model supply chain:** the cross-encoder is pinned by revision and file digests (`autobot_shared/pinned_model_registry.py:168`).
- **Decay and guarded pruning:** a dry run by default, plus a lifecycle preview (`api/memory_lifecycle.py`).
- **Causal-relation extraction** (`knowledge/pipeline/cognifiers/causal_relationship_extractor.py`).
- **Rerank blend:** provenance boost, recency and staleness weights, MMR (`knowledge/search_components/reranking.py`).
- **Automatic recall/retain in chat:** `chat_workflow/llm_handler.py` `append_memory_context` and the stop hook; MCP memory tools.

### Found in passing
- Unwired memory read paths: `MemoryGraphQueryProcessor` (`autobot_memory_graph/semantic_search.py:181`) and `MemoryManager.prefetch/sync` (`memory/manager.py:90,104`). Filed as #23327.
- Correction to `agent-meta-harness-swarm-memory-and-guidance.md` §A3: the inline contradiction path *exists* but is unwired (#23320). It is not absent.

## Linked issues
- #23319 umbrella(memory): evidence-refining consolidation, write-time contradiction, fusion budgets
- #23320 bug(memory): write-time contradiction invalidation never runs — FactExtractionService has no production caller
- #23321 feat(memory): consolidation refines facts into evidence-carrying beliefs (quotes, source count, history) instead of delete-only
- #23322 feat(memory): agreement-gated triage of incoming facts before LLM consolidation (restates/new/changes/chatter)
- #23323 feat(memory): standing-question memory documents — full vs edit refresh, typed fallback reasons, dry run, kept trace
- #23325 feat(kb): per-arm candidate budget and rank-space boost in hybrid search fusion
- #23326 feat(kb): graph and temporal arms in hybrid search fusion, gated by the query classifier
- #23327 wire(memory): MemoryGraphQueryProcessor and MemoryManager.prefetch/sync have no production caller
- #17649 security(kb): 26 writers reach a vector store without passing the #16770 injection chokepoint
