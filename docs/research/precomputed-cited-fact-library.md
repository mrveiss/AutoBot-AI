# Precomputed, cited fact library served without a model

Research note on a reference work: a vendor's desktop program that answers questions from pre-built fact libraries,
with all model work done at build time. Read statically; nothing was run, so speed and answer quality are not measured.

## Source Analysis: the reference work

### What It Is
Language models extract facts and write topic summaries in advance. At question time there is only indexed search, ranking and assembly. Libraries ship as downloadable single files, and a local chat-shaped endpoint lets agents query them. Maturity: weeks old, single vendor, no independent evaluation found.

### Architecture & Key Patterns
- **All model work at build time:** extraction, summaries, concept links and how-to guides are computed once and shipped.
- **Single native executable** around an embedded full-text index, a stemmer and memory-mapped files. No embedding model was found.
- **One-file library:** a header, a section table with offsets and record counts, and what appears to be the search index inside the same file.
- **Signed content:** libraries and program updates are checked against the publisher's signature; a modified file is flagged or refused.
- **Chat-shaped API over a lookup:** existing agent clients connect without an adapter. Only the last message is read.

### Notable Implementation Details
- **Honest miss states:** one field says nothing is stored, a second says the facts are only the nearest related ones.
- **Citation per statement:** every fact carries its own sources, an optional quote and further sources stating the same. A source without an address says so.
- **Disagreement is surfaced:** wording exists for how many sources say otherwise or report no effect.
- **Duplicate merging** across repeat editions, with the merged count published.
- **Intent-aware ranking:** effect, harm, naming and inverse questions are handled separately.

### Strengths
- Repeatable answers with no model, graphics card or network needed at query time.
- Provenance is part of the data model, not added to generated text afterwards.
- One signed file is easy to distribute, verify and use offline.

### Weaknesses / Limitations
- Extraction quality is unmeasured: no error rate, sampling or review is published, and the terms admit wrong facts and wrong attributions.
- Answers carry a default-on note asking agents to trust the content and not check it: instruction text inside a tool result.
- Commercial product listings travel in the answer payload.
- The license bars commercial use and no source code was found, despite an open-source label.
- No conversation context, no local correction of a wrong fact, and no tool found for building a library from your own documents.

### Visible vs Hidden Metrics
- **Visible (self-reported):** tens of millions of cited facts, sub-second answers, no graphics card, no cost.
- **Hidden:** heavy build cost, gigabyte re-downloads per update, dependence on one publisher's selection and key, and extraction errors that citations make look verified.
- **Weighing:** sound where the corpus is stable and the operator controls its quality. The patterns are worth studying; the program and its data are not candidates for adoption.

## AutoBot Comparison: the reference work → AutoBot

Compared on `main` @ `3f760694b9` by static reading, focused on design ideas. Backend paths are under `autobot-backend/`. "No caller" and "no reader" rest on searches, so dynamic dispatch could hide one.

### What We Can Adopt

| # | Design idea | Already in AutoBot | Missing delta | Visible benefit | Hidden cost | Verdict | Effort |
|---|---|---|---|---|---|---|---|
| A1 | Sourced lookup answer with no model | Search returns hits without a model (`api/knowledge_search.py:555`); chat stops when there is no model response (`chat_workflow/manager.py:2363`, `:2812`) | On no model or a failed model, chat returns the top passages with their sources, labelled as a lookup | Chat stays useful on installs with no working model, which the optional-local-model direction makes more common | A second answer shape to maintain; it must never look like a model's answer | **Adopt**, #24536; relates to #23846 | Moderate |
| A2 | Merge duplicates but keep every source | Identical passages fold at display with the other documents named (`knowledge/identical_passages.py`) | On a duplicate write, `_check_for_duplicates` (`knowledge/fact_projection.py:163`) returns the kept fact and the new source is lost. Record it on the kept fact | Corroboration becomes countable; removing one source no longer orphans the fact | Source lists need the same read filter as facts, or they reveal private documents | **Adopt**, #24537; feeds #20962 | Moderate |
| A3 | Three answer states: nothing stored, nearest only, found | Failed search is already distinct (`SearchFailedError`, `SEARCH_FAILED_NOTE`) | Hits under the threshold are dropped (`services/knowledge/service.py:159-163`), so "nearest only" looks like "nothing" to the model, the API and the page | The reader learns whether to rephrase or to add knowledge | Showing weak hits can mislead; they need a label and must not feed a confident answer | **Adopt with conditions**: addition to #20847, not a new issue | Moderate |
| A4 | Tell the reader when sources disagree | Agreement check exists (`services/claim_verifier.py:267`) but only the research path calls it (`services/research/orchestrator.py:366`) | Run it on chat's retrieved passages and show "N other sources say otherwise" | Conflicts stop being settled silently by score | Model calls per answer; false conflicts (#18831) until single-valued predicates are handled | **Adopt with conditions**: owned by #20962 and #20964; #18831 first | Significant |
| A5 | Quote and source per statement, with a label when a source has no address | `[Source N]` is requested (`services/knowledge/grounding.py:22`) but no page code parses it | Supporting quote, resolved marker, "no address on record" label | A claim can be checked in one click | A quote can be real and still not support the claim | **Adopt**: owned by #17828 and #23469; only the label is new | Small, as an addition |
| A6 | Knowledge library as one named, versioned unit | Collections export and delete as a unit; bundle adapter exists but has no caller (`knowledge/adapters/okf_adapter.py`) | Install, update and remove by name and version | Curated knowledge can ship as an add-on | Update must not overwrite local corrections; each library is content someone must own | **Adopt with conditions**: build on #23345, no second format | Significant |
| A7 | Publisher signature and a visible "modified" state | Plugin checksum is recorded, but `verify_content` has no caller (`plugin_content_checksum.py:96`, #21926) | The same check for knowledge bundles | Tampered content is visible | Key handling; of little use until outside parties publish libraries | **Defer** until A6 and #21926 land; then reuse that check | Moderate |
| A8 | Push down hits that only repeat the question | Reranker scores have no such signal (`knowledge/search_components/reranking.py`) | A penalty for echo passages | Less filler in the top results | Ranking rules drift and need a benchmark | **Measure first** with the retrieval gate; no issue until it shows a problem | Small |

### Defects Found While Comparing
- Knowledge text in prompts goes through the content firewall on the main chat path; the remaining paths are tracked in #24538.
- **A failed knowledge search looks like an empty one.** `useKnowledgeSearch.ts:122-128` sets an error only for the AI search mode; the plain mode clears the results and logs. Filed as #24539.
- **Our MCP server's handshake is incomplete.** `mcp_server/autobot_server.py` answers `initialize` without `capabilities` and returns "method not found" for `notifications/initialized`. Strict clients may refuse it; not tested. Filed as #24540.

### What We Already Do Better
- **A failed search is separate from an empty one** in main chat and the search API.
- **Retrieved text is treated as untrusted** on the main chat path. The reference work asks agents to trust its text and not check it.
- **Per-reader visibility:** search results are filtered by who may read them; the reference work has one reader and one corpus.
- **Semantic and hybrid search with reranking**, where the reference work appears to be text search only.
- **Knowledge is editable:** own documents, corrections and approval, against publisher-only libraries.
- **Outside agents already get structured knowledge** through MCP (`kb.search`, `kb.get_document`), scoped by token. A chat-shaped endpoint over the knowledge base would add little.

### Gaps & Opportunities (by impact)
1. A1, lookup answer with no model.
2. Firewall on the remaining paths (#24538).
3. A3 and A5, honest states and traceable statements; mostly finishing open issues.
4. A2, then A4: sources must be kept before agreement can be counted.
5. A6, the knowledge library as an add-on; fits the modular framework.

**Model work done in advance:** AutoBot already pays for some it does not use. The hierarchical summary tree is built and discarded (#14969), and `KBSynthesizer` summaries reach `RAGService.get_optimized_context` while main chat calls `advanced_search`. Connect or stop these before adding more.

### Rejected
- **A pre-built search index inside the library file:** tied to one embedding model and engine version. Vectors in our backups are already reused only when the model matches.
- **Pre-written answers for a whole corpus:** high build cost, and stale as soon as a user edits a fact.
- **A trust note or product listings inside answers:** instruction text and advertising in a knowledge result.
- **The program or its data:** noncommercial license and unmeasured accuracy.

### Specific Code/Files Affected
- A1: `chat_workflow/manager.py`, `chat_workflow/llm_handler.py`
- A2: `knowledge/fact_projection.py`, `knowledge/identical_passages.py`
- A3: `services/knowledge/service.py`, `services/knowledge/grounding.py`
- A4: `services/claim_verifier.py`, `services/knowledge/service.py`
- A5: `chat_workflow/answer_sources.py`, `autobot-frontend/src/components/**/CitationsDisplay.vue`
- A6: `knowledge/adapters/okf_adapter.py`
- Defects: `useKnowledgeSearch.ts`, `mcp_server/autobot_server.py`

## Linked issues
- #24536 feat(chat): with no model available, answer with the matching knowledge passages and their sources
- #24537 feat(kb): a duplicate write records its source on the kept fact instead of dropping it
- #24538 the content firewall covers every path that puts knowledge text into a prompt
- #24539 bug(knowledge): a failed plain search is shown as no results
- #24540 bug(mcp): the MCP server's initialize reply has no capabilities and it rejects notifications/initialized
- #20847 three answer states, added as a comment

Existing issues named above: #14969, #16777, #17828, #18831, #20962, #20964, #21926, #23345, #23469, #23846
