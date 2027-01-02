# Evidence-chained investigation agent: loop guards, verification and source graph

Research note on a reference work: an autonomous public-records investigation agent with a desktop knowledge-graph view. Analysis date 2026-12-21.

## Source Analysis: a public-records investigation agent (the reference work)

### What It Is
An autonomous "investigation agent" for public-records / OSINT work: it ingests heterogeneous datasets (campaign finance, lobbying, contracts, sanctions, corporate registries), resolves entities across them, and writes evidence-chained findings. Two front ends share one design: a command-line agent and a native desktop app (compiled core + web frontend with a graph view). Maturity: early, single-maintainer, popular but not maintained.

### Architecture & Key Patterns
- **Recursive LM engine** : one tool-calling loop per depth; `subtask` recurses with an equal-or-lower-tier model, `execute` spawns a leaf on the *lowest-tier* model with no delegation tools. Max depth 4, max steps 100 per call, wall-clock deadline.
- **Model tiering by name** (`_model_tier`): top / middle / small model families map to tiers 1/2/3; one family is tiered by reasoning effort. Delegation to a *higher* tier is refused.
- **Parallel siblings**: `subtask`/`execute` calls in one turn run in a `ThreadPoolExecutor`; a per-group **write-claim map** (`WorkspaceTools._register_write_target`) rejects a second sibling writing the same path ("Parallel write conflict").
- **Acceptance-criteria judge** (`_judge_result`): optional mode where every subtask must carry criteria; a cheap model returns `PASS:`/`FAIL:` appended to the observation.
- **Implement-then-verify prompt doctrine** : analysis and verification by *uncorrelated* executors; the verifier only runs given commands and returns raw output.
- **Budget/context self-awareness**: every tool result is prefixed `[timestamp] [Step n/N] [Context used/window tokens]`; at ≤50% and ≤25% remaining steps a BUDGET WARNING/CRITICAL text is appended ("partial result beats no result"). Condensation at 75% of a hard-coded per-model context-window table.
- **Runtime policies**: identical `run_shell` command >2× at the same depth is blocked; heredocs and interactive programs (vim/less/top…) blocked by regex.
- **Hash-anchored edits** (`hashline_edit`): `read_file` emits `N:HH|line` with a 2-hex CRC32 of the whitespace-stripped line; edits cite `N:HH` anchors and are refused on mismatch, with ±2 lines of current context returned.
- **Data-source wiki → knowledge graph**: `<workspace>/wiki/index.md` category tables + per-source markdown with a "Cross-Reference Potential" section; parses names into a in-memory graph (edges = exact-name cross-refs), re-built by a 2 s mtime-poll watcher; desktop renders it live.
- **Background wiki curator** : after each main step, a ≤8-step side agent with a restricted tool list reads the last assistant turn + tool results (≤8k chars) and updates the wiki.
- **Session replay log** : JSONL of every model call (messages, raw response, tokens, latency), child loggers per subtask; turn summaries carried into the next turn's first message.
- **Demo mode**: censors entity names and workspace paths in output for screen recordings.
- **Domain adapters** : 12 fetchers for US public datasets (national election-finance, securities filings, federal spending, sanctions lists, leak databases, lobbying, workplace-safety, environmental, banking, procurement, nonprofit and census sources), each with a unit test.

### Notable Implementation Details
- Entity-resolution prompt section mandates a canonical-entity map, per-match record of fields matched + match type (exact/fuzzy/address) + confidence, and separating confirmed from uncertain matches; findings as *claim → evidence → source → confidence*, distinguishing direct / circumstantial / absence-of-evidence.
- "Epistemic discipline" prompt block: empty output is a fact about the capture mechanism, not the file; check outcomes not exit codes; three empties in a row → redirect to a file and read it.
- The tracked / are one hard-wired city investigation (contract vendors × campaign donors: normalised names, token index ≥4 chars, aggressive normalisation, "red flags", bundled donations) — an artefact of a demo run, not a reusable library.

### Strengths
- Clear, compact doctrine for evidence-grounded investigation output (claim/evidence/source/confidence; direct vs circumstantial vs absent).
- Cheap, effective agent-loop guards: step/context stamps on every observation, staged budget warnings, repeat-command block.
- Hash-anchored line edits remove the "stale old_text" failure class for model edits.
- Sibling write-claim conflict detection is a small, correct answer to parallel sub-agents clobbering files.
- Live entity/source graph is a strong UX for this domain.

### Weaknesses / Limitations
- **Judge fails open**: no factory, model-build error, empty reply or exception all return `PASS` . The verification gate silently disappears on error.
- **Curator write scope is prompt-only**: the curator's tool list includes `write_file`; "ONLY modify files under <workspace>/wiki/" is enforced by the system prompt, not by a path check in code . The curator consumes raw tool output (web pages, datasets) — an injection path to arbitrary workspace writes.
- **No shell sandbox**: `_resolve_path` confines file tools to the workspace, but `run_shell` runs `/bin/sh` in the workspace with no isolation; heredoc/interactive regexes are the only shell policy.
- **No untrusted-content handling**: fetched pages/datasets go straight into model context and curator context.
- Tiering by model-name substrings and a hard-coded small-model ID; hard-coded context-window table; tests rely on mocks.
- Graph edges depend on exact-name string matches written by an LLM ("imprecise names break edges").
- Two parallel implementations (two languages) of the same engine — duplication the author must keep in sync.
- Unmaintained for months.

### Visible vs Hidden Metrics
- **Visible:** high public popularity counts; "19 tools", multi-provider, desktop binaries; recursive delegation and live graph (self-described, no benchmarks published).
- **Hidden:** fail-open verification and prompt-only scoping mean the "evidence-backed" claim rests on model compliance; unsandboxed shell plus untrusted web data is a real operational-risk surface; dual codebases in two languages double maintenance; domain adapters are US-only; project is effectively abandoned (no fixes upstream).
- **Weighing:** as a product to adopt — hidden costs dominate (security posture, abandonment). As a pattern source — the low-cost ideas (evidence-chain output schema, step/context stamps, hash anchors, sibling write claims, uncorrelated verifier) carry their value without inheriting those costs.

### Notes on fetched content (untrusted-content contract)
- No injected instructions found in the material read.

## AutoBot Comparison: the reference work → AutoBot

Audit base: `origin/main` at 2026-12-21. The live chat loop is `autobot-backend/chat_workflow/` (`graph.py`, `manager.py`, `tool_handler.py`). `autobot-backend/agent_loop/loop.py` `AgentLoop` has no production caller (#11221, #14031), so code that only it uses is counted as not live.

### What We Can Adopt

| # | Candidate | AutoBot home | Already-exists audit | Visible benefit | Hidden cost | Verdict | Effort |
|---|---|---|---|---|---|---|---|
| A1 | **The judge's error path fails closed** (the reverse of the reference work, which fails open everywhere) | `autobot-backend/judges/workflow_step_judge.py` `should_approve_step` | The error-sentinel path follows `JUDGE_FAIL_CLOSED` (`judges/__init__.py:65`, #17307). The generic `except Exception` at `workflow_step_judge.py:331-333` returns `True, "Approved (evaluation error occurred)"` whatever the flag says. | A broken judge can no longer approve a step. | Steps are held while the judge is down. | adopt (defect fix, under #17304) | trivial |
| A2 | **Step and context stamp on each observation** (`[Step n/N] [Context used/window]`), plus warnings at ≤50% and ≤25% of the budget left | `chat_workflow/manager.py:1878` `_build_continuation_prompt`; `graph.py:318` `_inject_mid_conversation_warning` | The stamp shows `Step n` only, with no `/N` and no token use. The cap `MAX_CONTINUATION_ITERATIONS` (`chat_workflow/limits.py`) is never shown to the model. The injected warnings are RLM and tool-loop hints only. | The model plans to its budget, and a partial answer beats a timeout. | A few tokens per step. The stamp has to come from real counts, not a hard-coded table. | adopt | trivial–moderate |
| A3 | **Uncorrelated verifier**: a fresh, context-free executor re-runs the stated check commands and returns raw output, which is then judged against the acceptance criteria | delegation (`chat_workflow/delegation.py`) and the work-item ACs (`llc/models/work_item.py:72` `acceptance_criteria_done`) | ACs are manual booleans. `llc/adapters/autobot_agent_adapter.py:530` only puts them in the prompt. `chat_workflow/verifier_flag.py` is a check before the call, not a re-run of results. `rlm/evaluator.py:144-165` fails closed but checks itself. | Evidence-backed "done", which matches our own evidence-before-done rule. | One extra cheap-model run per verified item, and the check commands must be safe to re-run. | adopt-with-conditions (verified items only, behind the existing approval policy) | moderate |
| A4 | **Delegation tiers**: refuse delegation to a higher model tier; leaf executors go to the cheapest tier | `chat_workflow/delegation.py:184` (`selected_model=config.llm.default_model`) | The depth cap exists (`delegation.py:262`, default 2), and so does the boundary refusal (`:274`). `llc/services/model_tiers.py` tiers hires only. `llm_shared/tiered_routing/cost_router.py:57` `CostRouter` is built only in tests. | Lower cost per delegated leaf. | Delegation is off by default (`AUTOBOT_DELEGATION_ENABLED`), so the win waits until it is on. Tiers must come from config, not model-name substrings. | adopt-with-conditions (wire the existing `CostRouter` and `model_tiers`, do not add a third tier map) | moderate |
| A5 | **Write claims between sibling sub-agents**: a path-claim map per parallel group rejects a second writer | parallel delegation (none today) | `tools/parallel/analyzer.py:81` `DependencyAnalyzer` orders same-path writes and runs only in the dormant `AgentLoop`. Delegation is sequential. | Prevents clobbered files once siblings run in parallel. | No value until parallel delegation exists. | rejected for now (no parallel siblings); revisit with parallel delegation | trivial when needed |
| A6 | **Hash-anchored line edits** (`N:HH`, refused on mismatch, with current context returned) | none: AutoBot has no native file-edit tool (`autobot_shared/tool_catalogue.py:327` names only) | `def (edit_file\|write_file\|read_file)` has no hits. | Removes edits against a stale version. | It is a new tool surface, which would mean building an edit tool we do not need. | rejected-by-hidden-metrics (no edit tool to harden) | — |
| A7 | **Evidence-chain findings**: claim → evidence → source → confidence, labelled direct / circumstantial / absence of evidence | `chat_workflow/answer_sources.py` | There is one source per tool step, plus a check of quoted values. `circumstantial\|absence.of.evidence\|evidence_chain` has no hits. | Research and analysis answers that separate what was shown from what was inferred. | A schema plus prompt rules, and the UI has to render the label. | adopt-with-conditions (research and analysis answers only) | moderate |
| A8 | **Match type and confidence recorded per entity match** (exact / fuzzy / address) | `autobot-backend/utils/entity_resolver.py` | `models/entity_mapping.py:33` `SimilarityMethod` has the enum. `entity_resolver.py:196` stamps the whole batch `HYBRID`, and `:236` hard-codes `confidence=0.8`. | Auditable merges, and doubtful aliases can be reviewed. | Small: the values already exist where the match is made. | adopt | trivial |
| A9 | **Live graph updates while the agent works** | `autobot-frontend/src/components/knowledge/KnowledgeGraph.vue` (cytoscape, `:714`) | Refresh is manual (`refreshGraph`, `:11`). `graph_updated\|entity_created\|kb_updated` events have no hits. | You can watch the knowledge being built. | A new event type, which goes through `EVENT_STATE_DOCTRINE.md`, plus frontend work. | adopt-with-conditions (one KB-change event on the existing bus) | moderate |

### What We Already Do Better
- **Untrusted content.** Fetched search and browser text is wrapped as untrusted (`chat_workflow/tool_handler.py:1051` `_wrap_untrusted_search_text`, #21877; `browser_tool_handler.py:341`, #12757). The reference work passes raw pages to both the main agent and its curator.
- **KB write scope is enforced in code.** `knowledge/write_scope.py` (#19517) is used by `tools/kb_write_tools.py:39`. The reference work's curator holds `write_file` and stays in scope only because its prompt says so.
- **Repeat detection.** `autobot_shared/repetition_guard.py:120`, wired at `tool_handler.py:2976`, keys on call plus result and skips pollable tools. That is more precise than the reference work's raw count of identical command strings.
- **Shell risk gating.** `tools/terminal_tool.py` uses the SecureCommandExecutor risk score plus approval for MODERATE and above. Neither project has an OS sandbox.
- **Single implementation.** The reference work keeps the same engine twice, in two languages.

### Gaps & Opportunities (by impact)
1. A1: a judge exception approves the step. It is live and gates workflow automation (`services/workflow_automation/step_evaluator.py:49`).
2. A3: acceptance criteria are never machine-verified.
3. A2: the model never sees its step budget or context use.
4. A8: entity matches carry a fake confidence.
5. A7 and A9: evidence labels and the live graph. These improve the UX but are lower priority.
6. A4 waits on delegation being turned on, and A5 waits on parallel delegation.

### Specific Code/Files Affected
- `autobot-backend/judges/workflow_step_judge.py:331-333`: return through the `JUDGE_FAIL_CLOSED` policy, not a hard `True`.
- `autobot-backend/chat_workflow/manager.py` (`_build_continuation_prompt`) and `graph.py` (`_inject_mid_conversation_warning`): add `n/N`, used/window tokens, and the staged budget warnings.
- `autobot-backend/chat_workflow/delegation.py`: pick a model tier through `llm_shared/tiered_routing/cost_router.py` and `llc/services/model_tiers.py`, and add a verify-executor mode.
- `autobot-backend/utils/entity_resolver.py:196,236`: record the method and score of each match.
- `autobot-backend/chat_workflow/answer_sources.py`: add an evidence kind and a confidence to each source.
- `autobot-frontend/src/components/knowledge/KnowledgeGraph.vue`: subscribe to a KB-change event.

## Linked issues

- #23554 bug(judges): workflow step judge approves on any exception, ignoring JUDGE_FAIL_CLOSED
- #23555 umbrella(agent-verification): verified, budget-aware, evidence-labelled agent work
- #23556 feat(agent-seam): uncorrelated verifier checks work-item acceptance criteria from re-run raw output
- #23557 feat(chat-workflow): step and context budget stamps on tool observations, staged budget warnings
- #23558 fix(knowledge): entity resolution records the real match method and confidence per match
- #23559 feat(chat): evidence-kind labels on answer sources (direct / circumstantial / absence)
- #23560 feat(knowledge): knowledge graph updates live from a KB-change event
