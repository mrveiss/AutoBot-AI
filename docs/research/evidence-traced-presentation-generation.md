# Evidence-traced presentation generation

Research on a reference work: an agent skill that writes consulting-style decks where every number is traced to a verbatim source excerpt.

## Linked issues

- #23468 umbrella(research): evidence-traced answers — per-claim excerpts, re-checked sources, recomputed numbers
- #23469 feat(research): citations carry the verbatim excerpt, locator and access date that support each claim
- #23470 feat(research): re-fetch each cited source and check the quoted excerpt is still there
- #23471 feat(research): recompute derived numbers in answers from their cited inputs
- #23472 feat(agent): adversarial pass on decision and report answers before they are final
- #23473 feat(orchestration): plan approval before execution, as a choice card with the recommended option first

## Phase 1: Source analysis

### What it is
The reference work is an agent skill, packaged for several agent hosts, written by a former management consultant. It turns a brief, files or an existing analysis into a presentation deck with native, editable charts, plus a separate `<deck>-sources.xlsx` workbook. The workbook has one sheet per slide, and each number on a slide has its value, source, URL, verbatim excerpt and locator, with live Excel formulas for derived values. It has five modes: compile/restyle, full deck, deep deck (30–60 slides, seven-step problem solving), storyline-only ("ghost deck") and single slide. Its current path is mature: a JSON Schema, a large rule checker, a renderer and an example corpus that passes QA. There is also an older, separate path (a CLI calling a hosted LLM API with a strategist/analyst/composer/critic agent pipeline and a "learner" loop). Nothing in the skill references it, so it reads as legacy that was left in place.

### Architecture & key patterns
- **One spec as the single source of truth.** `docs/spec/storyline.schema.json` (JSON Schema 2020-12, ~111 KB) describes the whole deck: `governing_thought`, `exec_summary[]`, `slides[]`, `data_points[]`, `sources[]`, `data_requirements[]`, `decision_audit`, `qa`. Every mode writes the same spec; the modes differ only in how far each slide's `status` gets (`ghost → drafted → filled → qa_passed`).
- **The LLM writes the spec; deterministic code does everything else.** The skill (`skill/SKILL.src.md`, ~22 KB) is the workflow. Three Python scripts are the tools: `check.py` (QA, exit 1 on fail), `verify.py` (re-fetches every web source and looks for the excerpt), and `render.py` (pptx + xlsx).
- **Numbers cannot be written straight onto a slide.** Every chart/KPI/sidebar value is a `point` that is either `{"data_ref": id}` (which must resolve to a data point with a `source_id`) or `{"placeholder": true, "label": "<data needed>"}`. The schema itself makes "a number without a source" unrepresentable.
- **Principles are fields, so violations are machine-checkable.** Examples: `lead_message.highlights` must equal the chart's highlight (A-02), `count_word` must equal the element count (A-04), and numbers in a title must be declared and appear in the body (A-01). Rules come in families: B (the author's own, they win), A (measured on a corpus of public decks), V (source verification), D (deep deck), G (general practice: Minto, Zelazny, MECE).
- **Deliberate split between structural and judgment checks.** `docs/spec/README.md` §4 lists what `check.py` enforces and, separately, what is left to an LLM judgment pass recorded in `qa.results` (B-01 "readable from titles alone", G-03 MECE…).
- **Human checkpoints as multiple choice only.** Brief → storyline approval (before any data work) → gap fill. The recommended option is always first, and the skill never asks open questions.
- **Build pipeline.** Sources live in `skill/`, `renderer/`, `tools/spec/` and `templates/`; `tools/build_skill.py` generates `plugin/skills/...`, and `--check` fails if the committed copy drifts.

### Notable implementation details
- **Excerpt re-verification (V-05), `verify.py`.** It fetches HTML/PDF (pymupdf → pypdf fallback)/XLSX/CSV. It normalises quotes, dashes and NBSP, then matches the excerpt verbatim, or as a ≥0.85 near match around the excerpt's figures, or as a table-cell match ("column X = value" with ≥70% label-word overlap). It records `{result, at, by}` per data point, keeps any `verifier`/`user` verdict already there, and exits 1 on `not_found`. That turns "the LLM cited a source" into "the page still says it".
- **Value-in-excerpt check, `check.py`.** `excerpt_numbers` parses scale words (thousand/mn/bn/k/M/B…) and unit scale (`$M`, `$B`) so `value_in_excerpt` can accept "4.2 billion" for 4,200 $M within a tolerance. It also has a foreign-currency detector.
- **Derived values carry a safe-eval `calc`.** An AST evaluator whitelists only + − × ÷, so `check.py` can recompute the value and fail on a mismatch. The same expression becomes a live Excel formula in the sources workbook.
- **Estimate discipline (B-08/B-13).** Estimates need `estimate: true`, `assumptions` and a visible basis. Driver models need ≥3 inputs and must be more than one operation. Each driver carries a `range`, which feeds a tornado backup slide.
- **Decision audit (Step 2b), required for full and deep decks.** It has four checks: constraints and known costs recomputed into the headline, strongest alternative tested with the same numbers, failure threshold (low/base/high), and title-claims ≤ evidence. Where the host can start a subagent, the skill gives this "argue against the recommendation" pass to one.
- **Real font metrics for layout, `measure.py`.** Pillow measures wraps with the actual font files and metric-compatible fallbacks (Liberation/Carlito/Gelasio), so the renderer flags overflow, or a fit only below 12 pt, before the user sees it.
- **Style lint.** Title ≤25 words (fail) / ≤21 (warn). Sentence-shape variety (A-09, so not "X, so Y" on every slide). Unit wording ("percentage points" in sentences, "pp" only in labels). Density bands per slide (A-12).

### Strengths
- The provenance chain is end to end and checkable: slide value → data point → verbatim excerpt → live re-fetch → workbook row → Excel formula. Few generation tools make an unsourced number unrepresentable at the schema level.
- The split between deterministic guards and LLM judgment is clean and documented, with explicit rule IDs.
- "Approve the storyline before data work" puts the human gate at the cheapest point to change direction.
- Missing data degrades openly: placeholder plus "DATA NEEDED" sticker plus a data-requirements entry, never a guess.
- The adversarial decision-audit pass is built into the workflow, not left optional.

### Weaknesses / limitations
- **Two codebases in one repo.** A legacy directory (an LLM-API multi-agent CLI with a "learner" that rewrites `docs/logic.md`) is disconnected from the skill path. `renderer/` and `tools/spec/` are duplicated byte-for-byte into `plugin/`, and only the build `--check` holds them together.
- **Monolith files.** `pptx_render.py` is ~238 KB with 118 top-level functions, and `check.py` is ~80 KB. They are hard to review or extend.
- **Excerpt verification proves presence, not meaning.** A matching excerpt can still be mis-defined (currency, period, population). Those checks (V-01..V-04) rest on the LLM's own diligence. `verify.py` also uses a bare `urllib` fetch with a fixed UA: no SSRF/egress policy, no JS-rendered pages, and paywalls come back as `unreachable`.
- **No tests** in the tree beyond the example specs passing `check.py`.

### Visible vs hidden metrics
- **Visible:** "a source for every number"; 30+ slide types and 7 themes; rules measured on a public-deck corpus (self-reported, and the corpus isn't shipped, only links and abstract rules); the before/after checker output in the README (self-reported).
- **Hidden:**
  - Maintenance load of a ~110 KB schema and ~80 KB checker that move together.
  - The duplicated plugin copy.
  - A legacy pipeline that misleads anyone who reads the legacy directory first.
  - A python-pptx coupling: a 238 KB renderer tied to one library's object model.
  - Live web fetches at verify time, with network, rate-limit and site-drift failure modes. `not_found` can mean "the page changed", not "the quote was wrong".
- **Weighing:** for a single user making a deck, the hidden costs are borne by the author and the visible wins hold. For anyone adopting the *code*, the monoliths and duplication make it costly. The portable value is the *patterns*: the schema-enforced provenance point, the excerpt re-verification, the calc-as-formula and the decision-audit gate. Lifting the renderer is not where the value is.

## Phase 2: AutoBot comparison

Audit against `origin/main` @ 62b3c4ed. Paths are under `autobot-backend/` unless noted. Every "absent" below is backed by `git grep` runs. The patterns searched: `citation`, `excerpt|verbatim`, `accessed_at`, `verify_citation|excerpt_match|quote_check`, `openpyxl|xlsxwriter|=SUM(`, `from pptx|Presentation\(\)`, `devil'?s.?advocate|red.?team|critic_agent`, `plan_approval|ChoiceQuestion\(`, `ImageFont|textlength`.

### What we can adopt

| # | Pattern | Applies to | Already-exists audit | Visible benefit / hidden cost | Verdict | Effort |
|---|---|---|---|---|---|---|
| 1 | **Per-claim provenance record:** each cited claim stores a verbatim excerpt, a locator, the URL or doc id and the date accessed | `services/research/models.py` `ResearchFactCitation`; `api/schemas_chat.py` `Citation` | PARTIAL. `ResearchFactCitation` has only `fact_id, source_url, source_doc_id` (`models.py:27-32`). `Citation` has `id, source_type, title, uri, score` (`schemas_chat.py:181-195`) and is built from the query's top-5 KB hits (`api/chat_citations.py:22-39`), not from claims. `knowledge/chunk_provenance.py:52-66` already keeps `page_spans` but does not pass them on. `KBSource.text` and `VerifiedClaim.source_text` (`services/knowledge_grounding_models.py:108-126, 255-272`) show the excerpt field has a precedent | **Benefit:** a user can check any claim without re-running the search. **Cost:** schema change across research, chat and frontend chips; excerpt storage size | adopt | moderate |
| 2 | **Excerpt re-verification:** re-fetch the cited source and check the excerpt is there (verbatim, fuzzy around the excerpt's figures, or as a table cell) | `services/research/` as a post-synthesis step; results saved per citation | ABSENT as a re-fetch. What exists: a word-overlap check against the page *as fetched at extraction time* (`services/research/extractor.py:56-63`, `_MIN_SUPPORT_OVERLAP=0.5` at `:29`); LLM corroboration (`services/claim_verifier.py:106-158`); and a code-citation check for repo `file:line` only (`agents/ac_criteria.py:296-322`). A re-fetch must go through `web_fetch/fetcher.py` `WebFetcher.fetch` → `ssrf_guard.pinned_request_with_redirects`, or `autobot_shared/security/ssrf_guard.py` `fetch_safe_url`, with the public-only policy (`http_egress_guard.assert_public_egress`), because cited URLs come from the LLM | **Benefit:** catches excerpts that were paraphrased or misquoted. **Cost:** an extra fetch per source (latency, rate limits); `not_found` is ambiguous when the page has changed; PDF and spreadsheet text extraction to keep up | adopt-with-conditions: on demand or async, never on the chat hot path; reuse the existing extractor and parser | moderate |
| 3 | **Derived-number recompute:** an LLM-stated arithmetic value carries a whitelisted-op expression over cited inputs, and the code recomputes it | research synthesis numbers | ABSENT for LLM output. `utils/safe_expression_evaluator.py:14,171` (an AST evaluator for + − × ÷) exists and is only used by DAG and workflow conditions (`orchestration/dag_executor.py:394`) | **Benefit:** wrong arithmetic in an answer becomes a hard fail. **Cost:** a prompt contract for the model to emit `calc`; few research answers carry derived numbers | adopt-with-conditions: reuse `safe_expression_evaluator`; only once #1 exists | trivial once #1 lands |
| 4 | **Adversarial pass on a recommendation:** constraints and known costs recomputed, the strongest alternative tested, a failure threshold, and title claims no bigger than the evidence | answers and plans that recommend a decision (research reports, company-OS decisions) | PARTIAL. The pre-action verifier refutes *sensitive tool actions* before approval (`autobot_shared/pre_action_verifier_guard.py`, wired at `agent_loop/loop.py:1661`, on by default at `agent_loop/types.py:266`). RLM self-reflection scores answers (`chat_workflow/graph.py:610-640`). Nothing attacks a *recommendation* | **Benefit:** a decision answer states its failure threshold and alternative. **Cost:** an extra LLM pass per decision answer, and deciding when an answer counts as a "decision" | adopt-with-conditions: scope it to explicit decision and report outputs, reusing the pre-action verifier's second-model plumbing | moderate |
| 5 | **Multiple-choice checkpoints with a recommended option first,** and plan or storyline approval before expensive work | approval cards; plan approval | PARTIAL. Approvals are binary approve/deny (`chat_workflow/graph.py:735`, `components/approvals/ApprovalEnvelope.vue:40-57`). Plan approval is unwired: `orchestration/workflow_executor.py:1209` `request_plan_approval` has no callers, and `orchestrator.py:516` says `require_plan_approval` is "not implemented". `llm_shared.decisions.ChoiceQuestion` exists for LLM-side choices | **Benefit:** a human gate at the cheapest point to change course. **Cost:** a new card type and a frontend component | adopt. Wiring the existing `request_plan_approval` is unfinished work, not new work | moderate |

### Rejected by hidden metrics
- **Deck (PPTX) and sources-workbook generation.** AutoBot has no PPTX or XLSX writer; python-pptx and openpyxl are only used to read files. The reference renderer is a 238 KB single file tied to one library's object model. AutoBot already exports PDF (canvas `api/canvas.py:346`) and DOCX/PDF (transcriber `transcriber/export/`). The maintenance load outweighs the benefit until a user asks for decks. If a user does ask, a sources sheet attached to existing PDF/DOCX exports would carry the provenance value without a deck engine.
- **Text fit with real font metrics.** AutoBot only renders to HTML, PDF and DOCX, where layout engines already handle wrapping. Nothing would use it.

### What we already do better
- **Egress safety on verification fetches.** The reference re-fetches with a bare `urllib` call; AutoBot fetches through a pinned-IP, per-hop-checked SSRF guard (`ssrf_guard.py` `pinned_request_with_redirects`, `fetch_safe_url`).
- **Corroboration across independent sources.** `claim_verifier.py` deduplicates sources by domain and needs at least K that agree. The reference checks only that the one cited page contains the quote.
- **Deterministic vs judged evaluation.** `eval/runner.py:9-16, 81-87` and `eval/live_classify.py:33-40` separate code detectors from judges, and they run continuously on live traffic, not once per artifact.
- **Pre-action refutation for side-effecting tools.** It exists, is on by default and is audited (`services/verifier_audit.py:7`). The reference has nothing for actions.

### Gaps & opportunities, by impact
1. Per-claim excerpt + locator provenance (#1). It is the foundation for #2 and #3.
2. Re-fetch excerpt verification through the guarded fetcher (#2).
3. Wiring plan approval (`request_plan_approval`, currently dead) and multiple-choice cards (#5).
4. An adversarial pass for decision and report answers (#4).
5. Recomputing derived numbers (#3).

### Specific code/files affected
- `services/research/models.py`: add `excerpt`, `locator`, `accessed_at` and `verified` to `ResearchFactCitation`.
- `services/research/extractor.py` and `synthesizer.py`: keep the supporting span when a fact is extracted and carry it to the citation.
- `api/schemas_chat.py` `Citation` and `api/chat_citations.py`: optional `excerpt` and `locator` taken from `chunk_provenance` page spans; frontend `CitationsDisplay.vue` shows them.
- New verification step in `services/research/`, calling `web_fetch/fetcher.py` `WebFetcher.fetch` and reusing the existing document parser for PDF and spreadsheet sources.
- `orchestration/workflow_executor.py:1209` and `orchestrator.py:516`: wire plan approval. `chat_workflow/approval_binding.py` and `ApprovalEnvelope.vue`: add an options-with-recommendation card.
- `utils/safe_expression_evaluator.py`: reuse for `calc` recompute.
