# Distilling executable agent skills from human-created resources

Research note on a reference work: a vendor research group's framework that turns tutorials, reference artifacts,
articles and code into executable, tool-run agent skills, with licence, quarantine, QA and render gates on ingestion.

## Source Analysis: the reference work

### What It Is
A framework that **distils human-created multimodal resources** — tutorial videos, reference artifacts (slide images, files), articles and code repositories — into **executable skills** that an agent browses, composes and runs through real software tools via per-domain MCP servers. Five shipped domains: web pages, slide decks, spreadsheets, 3D scenes and music production (CAD and a game engine named in the description). Ships the runtime plus large distilled libraries (`skills_wiki/<domain>/`, `skills_library/<domain>/`, thousands of entries per domain).

### Architecture & Key Patterns
- **Source connectors** (`sources/`, `SourceConnector` ABC): video, code-repository, article and static-artifact connectors; each returns `CandidateSkill` records and declares a `source_type` so a **per-cycle source-mix policy** routes quotas; `acquire(remaining_quota)` may return fewer.
- **Distillers:** per-domain distiller prompt (a prompt file per domain); video analysis via a hosted multimodal model; vision shell extractor (`extraction/distiller_shell.py`) turns a slide image into a parameterised layout with slot schema + render code, constrained by a few-shot seed and a helper library ("do not fabricate colours or fonts").
- **Three skill kinds** in one store (`extraction/schemas.py`, pydantic v2): *shell* (parameterised whole-artifact layout with named slots), *snippet* (reusable code primitive), *inspiration* (visual reference: frames, palette, composition notes). Themes/archetypes are separate artifacts.
- **Wash pipeline** (`skill_wiki/wash.py`): deterministic pass copies code/text/visual into the wiki layout, runs QA against a declared `signature.json` entrypoint, then indexes or **quarantines**; optional LLM enrichment of applicability/tags/category path, with the deterministic output preserved unchanged when the LLM is unavailable or fails.
- **QA gates** (`skill_wiki/qa.py`): AST parse, import resolution, declared entrypoint, smoke fixture → `exec_ok`; **no smoke fixture = `exec_ok: null` (unknown), not false**, so the skill stays visible.
- **Hard quality gates for shells** (`extraction/quality_gate.py`): executes against sample slots; renders (headless office renderer) to a ≥20 KB PNG with no placeholder text; optional image-embedding visual similarity to the source frame. Failing → `status="candidate"`, hidden from default retrieval.
- **Licence gate on ingestion** (code-repository connector): repo SPDX licence read; permissive allow-list passes, anything else `"blocked"`, unknown `None`; wash quarantines `None` and `blocked`. Video sources are marked review-pending.
- **Registry** (`skill_wiki/registry.py`): per-skill modality bundle, file-locked manifest, versioned wash, JSON-schema'd `index`/`meta`, taxonomy.
- **Discovery/execution contract** (`skill_wiki/contract.py`): identical discovery surface across every domain MCP server; execution dispatched through a per-domain adapter declaring `capabilities.json`; a missing capability returns a structured `not_executable` result instead of crashing.
- **Retrieval:** cheap BM25 / bag-of-words top-N → **LLM rerank** to k (`llm_rerank.py`, fail-loud: every failure raises, callers must not swallow); embedding search with keyword fallback (`skill_retriever.py`).
- **Provenance manifest** (`skill_grounding.py`, `skill_trace_manifest.json`): the agent may adapt code, but which skills it claims to have used must stay explicit and auditable per produced artifact.
- **Hard budget caps** (`skill_wiki/budget.py`): read from config before any model-backed run, **refuse on missing values**, write `cap_reached.json` on hit, `budget-status` CLI.
- **Stale-registry guard** (`legacy_stale.py`): wraps MCP tools to detect a backend flip that would otherwise leave the old discovery surface serving silently.

### Notable Implementation Details
- Unknown is modelled explicitly (`exec_ok: null`, licence `None`) and routed to quarantine or visibility deliberately rather than treated as pass/fail.
- Deterministic-first with an LLM enrichment that can never degrade the deterministic result.
- Rendered-output gates (size, placeholder text, visual similarity) check the artifact, not just the code.

### Strengths
- End-to-end from human tutorials to runnable, tool-executed skills across very different domains.
- Strong ingestion hygiene: licence gate, quarantine, candidate status hidden from retrieval.
- Uniform discovery contract plus capability matrices keeps per-domain servers consistent.
- Provenance of skills used per output.
- Fail-loud rerank and refuse-on-missing budget config.

### Weaknesses / Limitations
- Heavy per-domain system dependencies (headless browser, office suite renderer, 3D module, soundfont synth) and provider lock-in in places (wash enrichment accepts only one vendor's API; rerank wired to one vendor's model).
- Enormous committed skill libraries (~20k files) — repo is mostly data.
- Huge single modules (`agent_executor.py` ~109 KB, `harness.py` ~71 KB, `cli.py` ~39 KB).
- Video licences are "review pending", i.e. not resolved automatically; scraping tutorials raises copyright questions the code only flags.
- Little evidence in the README of measured downstream gains.

### Visible vs Hidden Metrics
- **Visible:** thousands of distilled skills across five domains; runs real tools; licence and quality gates.
- **Hidden:** (1) content rights — distilling third-party videos and repos is a legal/licensing exposure the gate only partly covers; (2) per-domain renderer and toolchain installation and upkeep; (3) library maintenance — tens of thousands of entries drift as tools change; (4) retrieval quality depends on an LLM rerank on every search (cost, latency, provider dependency); (5) evaluation of whether skills help is thin.
- **Weighing:** the full pipeline only pays for a product built on content generation in specific creative tools. The separable, cheap ideas are the hygiene patterns: licence gate + quarantine at ingestion, unknown ≠ fail, candidate status hidden from retrieval, artifact-level render gates, capability matrices with structured not-executable results, per-output skill provenance, and refuse-on-missing budget caps.


## AutoBot Comparison: the reference work → AutoBot

Audited against `origin/main` @ 4a23df4dc8, 20.12.2026.

### What We Can Adopt

| # | Candidate | AutoBot target | Already-exists audit | Visible benefit | Hidden cost | Verdict | Effort |
|---|---|---|---|---|---|---|---|
| E1 | **Licence gate on skill intake**: read the package's SPDX licence; an allow-listed licence passes, any other is blocked, none is unknown; blocked and unknown are held for human review, never installed | `autobot-backend/skills/external_importer.py` (`import_git_repo` :206, `import_http_catalog` :274, `install_from_catalog` :326), `autobot-backend/skills/hub.py` (`install` :98) | `skills/manifest_parser.py:35` parses a `license` field; nothing reads it (`grep -rnE 'manifest\.license\|\.license\b\|\["license"\]'` over the backend: 0 hits outside tests); imports are always `SANDBOXED` (`external_importer.py:194`) and git URLs are SSRF-checked (`_validate_git_url` :68), but licence is never considered | an operator cannot install a skill whose licence forbids reuse without seeing it; the repo is public, so redistributing skills matters | an allow-list to maintain (SSOT config); manifests without a licence field land in review | **adopt** | moderate |
| E2 | **Unknown ≠ valid in skill validation**: a package whose code was never executed is "unverified", not valid | `autobot-backend/skills/validator.py` (`validate` :40, `SkillPackageValidation.valid`) | `validate` runs the Python syntax and MCP-startup checks only `if skill_py:` and returns `valid=len(errors) == 0`; a SKILL.md-only package is reported `valid=True` with nothing executed | `valid` means "checked and passed"; #23449's gate and the governance path can tell unverified from passed | callers that read `valid` must handle a third state | **adopt** | trivial |
| E3 | **Per-response skill provenance + visible trace loss**: each MCP tool-call span carries the conversation/message it served, so "which skills produced this answer" is answerable; dropped spans are counted, not only logged at DEBUG | `autobot-backend/skills/mcp_trace.py` (`new_span` :62, `write_span` :82), `api/skills.py` `/traces` :164 | spans are indexed by skill (`mcp_trace_idx:{skill}`, #4413) with no conversation or message field (`grep -nE 'conversation\|session\|message_id'` in `mcp_trace.py`: 0 hits); `write_span` "silently swallows all errors (DEBUG log only)" | the reference keeps a per-output manifest of skills used; AutoBot can answer it per message and audit it | one more field per span; a counter | **adopt** | trivial |
| E4 | Deterministic-first enrichment: an optional LLM pass may refine a result, but its failure never changes the deterministic one | `autobot-backend/skills/builtin/skill_router.py` | `_llm_rerank` (:120) raises on a missing LLM or malformed output, and its caller falls back to the keyword winner with `method="keyword_fallback"` and a warning (:209–224) — the same contract as the reference | — | — | **already exists** | — |
| E5 | Multimodal resource distillation (tutorial videos, slide images, articles) into executable skills, with rendered-artifact gates | — | — | thousands of skills in creative-tool domains | per-domain renderers and toolchains, content-rights exposure from third-party media, library upkeep; AutoBot is not a content-generation product in those tools | **rejected-by-hidden-metrics** | significant |
| E6 | Refuse a model-backed run when a budget cap is missing from config | — | AutoBot's chat budget gate deliberately allows a request when no policy exists or the store is unreadable (`services/chat_budget_gate.py`, `STORE_OUTAGE_ALLOWS_REQUEST`) — a product decision for interactive chat, not an omission | — | refusing chat on missing config would break every unconfigured install | **rejected** for chat; the batch passes (#23450's token budget) already specify refusal | — |

### What We Already Do Better
- **Skill routing degrades visibly:** `skills/builtin/skill_router.py:209-224` re-ranks with an LLM and falls back to the keyword winner on any failure, recording `method="keyword_fallback"` — the reference's deterministic-first contract, already in place.
- **Sandboxing of imports:** every imported skill is `SANDBOXED`, never auto-promoted (`external_importer.py:9`, :194); the reference runs distilled code in its domain servers without a trust tier.
- **Egress policy on intake:** git URLs resolve to publicly routable IPs only (`_validate_git_url`), and MCP transports thread the outbound SSRF policy (#11542, #13625); the reference's connectors fetch freely.
- **Governance and approval:** activation modes and approval records (`skills/governance.py`); the reference's "candidate" status is a retrieval filter, not an approval.
- **Validation runs the server:** `validator.py` starts the MCP server in an isolated manager and lists its tools, beyond the reference's parse/import/smoke checks.

### Gaps & Opportunities (by impact)
1. **E1** — licence is parsed and ignored on every intake path. New gap.
2. **E2** — "valid" covers "never executed". New gap, small.
3. **E3** — skill traces cannot answer "which skills served this message", and lost spans are invisible. New gap, small.

### Specific Code/Files Affected
- `autobot-backend/skills/external_importer.py`, `autobot-backend/skills/hub.py` — licence check before a package is stored; blocked/unknown routed to review (E1).
- `autobot_shared/ssot_config.py` — the licence allow-list (E1).
- `autobot-backend/skills/validator.py` — tri-state result (E2).
- `autobot-backend/skills/mcp_trace.py`, `autobot-backend/api/skills.py` — conversation/message ids on spans, a dropped-span counter, a per-message query (E3).

## Linked issues

- #23481 feat(skills): every skill intake path ignores the package licence — gate import on an SPDX allow-list, route blocked and unknown to review
- #23482 fix(skills): validation reports a never-executed package as valid — add a passed / failed / unverified execution status
- #23483 feat(skills): skill traces cannot say which skills served a message, and dropped spans are invisible — add conversation/message ids and a dropped-span counter
