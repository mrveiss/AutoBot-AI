# What makes model-generated agent skills useful

Research note on a reference work: an academic and vendor research group's large factorial study of skills that a
model extracts from agent trajectories (experience → extraction → consumption), and the quality rubric it derives.

## Source Analysis: the reference work

### What It Is
A research framework and empirical study of **model-generated agent skills** across their lifecycle: experience generation (a target agent runs tasks → trajectory pool) → skill extraction (an extractor model distils the pool into a domain skill) → skill consumption (the skill is loaded back into the target and re-evaluated). Five agent benchmarks (software bug fixing, text-based household navigation, spreadsheet manipulation, multi-turn function calling, web research) × six target models × five extractor models. Its value is mostly the **findings**, plus one drop-in artifact: a three-dimension quality rubric compiled into an extractor "meta-skill".

### Architecture & Key Patterns
- **Four-stage CLI:** run (raw experience) → convert (raw runner output → one unified trajectory schema, a converter per benchmark) → extract (→ a skill-set file) → run with the skill set (consumption).
- **Two extraction methods:** sequential (single pass, baseline) and parallel (primary): map — per trajectory, extract up to N **modes** (`type: success|failure`, `pattern`, `description`, `evidence`, `source_trajectory_ids`); reduce — hierarchical merge in groups of 10; then synthesise skills. Config caps the skill count, skill size (3,000 chars), modes per trajectory (3), and whether task feedback is included.
- **Extraction through tools:** a skill store exposes `list_skills / view_skill / read_skill_file / add_skill / update_skill / delete_skill / finish_extraction` as function-calling tools to the extractor, with an operation history and a character budget.
- **Consumption through progressive disclosure:** a read-only provider exposes `list_skills` (name + description, ~100 tokens per skill) → `view_skill` (full body + file listing) → `read_skill_file`; composable with any tool list; every access logged.
- **Skill schema** aligned with the open Agent Skills standard (SKILL.md frontmatter `name` slug ≤64, `description` ≤1024, body, `references/`, `scripts/`), plus `source_trajectories` provenance.

### Notable Findings (the main contribution — all self-reported)
1. **Skills help on average but not reliably:** beneficial in 75% of extractor–target pairs; 25% are harmed; domain-dependent (one domain: 47% negative).
2. **Extraction is a distinct capability:** the strongest executor model ranks *last* as an extractor; extractor choice is a compatibility problem, not a strength contest.
3. **The same skill helps or hurts depending on the consumer:** +4.93 for a frontier target vs −1.69 for a small (~9B) target on the same domain.
4. **Experience mix:** all-failure pools produce the worst skills; the best success/failure ratio is domain-specific.
5. **LLM judges cannot pick the better skill:** pairwise judge accuracy is **46.4% — worse than chance** — and drops as the true utility gap grows.
6. **Format is inert:** rewriting the same skill into different surface formats gives statistically indistinguishable gains.
7. **What matters:** concrete failure mechanisms with executable remedies. The validated rubric: (a) **failure-mechanism encoding** (name the concrete failure condition and causal chain), (b) **actionable specificity** (step-by-step, referencing domain objects, tools or APIs), (c) **high-risk action blacklist** (forbid look-correct-but-fail patterns, with reasons). Each dimension ~65–66% predictive of utility; anti-patterns: generic process advice, polished-but-generic guidance. Compiled into an extractor meta-skill that reportedly lifts utility across domains and targets.
8. **Transfer:** skills from strong experience pools transfer to other targets; from weak pools they can transfer negatively. Targets mostly absorb skills implicitly rather than calling them explicitly.

### Strengths
- Large factorial design (5 × 6 × 5) — findings about variance and failure cases, not only averages.
- Directly actionable negative results (judges unreliable at skill comparison; format irrelevant; skills can hurt).
- Clean, standard-aligned skill schema with provenance; progressive-disclosure consumption keeps prompt cost low.
- Mode-level map/reduce with evidence and source ids keeps extraction traceable.

### Weaknesses / Limitations
- Research harness, not a product: benchmark-specific converters and runners dominate the code (multi-MB vendored benchmark data).
- One domain skill per run in the examples; no lifecycle management (versioning, retirement, conflicts).
- Results self-reported; per-cell seeds and variance are not visible in the overview.
- Rubric dimensions are only ~65% predictive individually.

### Visible vs Hidden Metrics
- **Visible:** 75% of pairs helped; the meta-skill lifts utility across domains and targets; three validated quality dimensions.
- **Hidden:** (1) a quarter of skill deployments *hurt* — any system auto-adopting extracted skills needs a per-target measurement, not trust; (2) an LLM judge is not a valid substitute for that measurement (46.4%); (3) extractor/target compatibility multiplies the evaluation matrix; (4) the experience pool's success/failure mix must be curated per domain.
- **Weighing:** the cheap, high-value takeaways are the rubric (a prompt-level change to an extractor) and the negative findings, which argue for measured, per-consumer gating of skills and against judge-only gating. The framework itself is not worth adopting.

## AutoBot Comparison: the reference work → AutoBot

Audited against `origin/main` @ 62b3c4ed68, 19.12.2026.

### What We Can Adopt

| # | Candidate | AutoBot target | Already-exists audit | Visible benefit | Hidden cost | Verdict | Effort |
|---|---|---|---|---|---|---|---|
| D1 | **Extraction rubric + outcome-labelled input + provenance**: the extractor names concrete failure mechanisms with their causal chain, gives steps that reference real tools/objects, and lists high-risk actions to avoid with reasons; it is told whether the conversation's task succeeded or failed; each skill keeps evidence and its source conversation ids | `autobot-backend/services/skill_management/skill_extractor.py` (`ExtractedSkill`, `_build_extraction_prompt` lines 215–266) | the prompt asks for name, description, inputs, outputs, procedure, preconditions, `edge_cases` ("If X fails, do Y"), confidence — no failure-mechanism or avoid-list field, no anti-generic instruction; the conversation is passed as raw `[role]: content` lines with no task outcome; `ExtractedSkill` has no evidence or source-id field (the session id rides only in the SLM proposal metadata, `skill_proposer.py:119-127`) | the reference's validated dimensions (~65% predictive each; reported lift across domains and targets) at the cost of a prompt and schema change | an outcome label needs a source (task-outcome records exist via the self-improvement API, #930); longer prompt per extraction | **adopt** — one change to one file | moderate |
| D2 | **Per-consumer, measured gating; never judge-only** | #23449 (skill score gate) | #23449 gates on a held-out eval score per task class but does not say *for which consuming model*; the reference found the same skill +4.93 on one target and −1.69 on another, harm in 25% of pairs, and an LLM judge choosing the better skill only 46.4% of the time | a skill is activated for the model that will use it, on replayed evidence | the eval matrix grows by consuming model — limit to the models actually routed to | **adopt** as an addition to #23449 | trivial (delta) |
| D3 | **Progressive disclosure of skills to the agent** (names + descriptions in the prompt, body on selection, files on demand) | #18165 (open) | #18165 already proposes exactly this for the chat agent | — | — | **already tracked** — no new issue | — |
| D4 | **Success/failure mode map–reduce across many trajectories** | #14030 (cross-session distillation, open) | #14030 owns the cross-conversation pass; the reference's finding that all-failure pools give the worst skills and the best mix is domain-specific is a design input there | — | — | **already tracked** (noted for #14030's design) | — |
| D5 | The reference's benchmark framework (converters, runners, factorial evaluation) | — | — | — | benchmark-specific code with multi-MB vendored data; AutoBot's eval harness (`autobot-backend/eval/`) is the one home | **rejected-by-hidden-metrics** | significant |
| D6 | Reformatting skills into a preferred surface format | — | — | — | the reference found format changes statistically inert | **rejected** (evidence says no effect) | — |

### What We Already Do Better
- **Prior-art de-duplication:** `_build_extraction_prompt` passes already-registered skills and tells the extractor that an empty result is correct and expected (#12809) — the reference's extractor has no such guard against restating existing skills.
- **Governance and review:** proposals go through SLM policy, governance modes and approval records (`skills/governance.py`, #18367); the reference has no adoption step at all.
- **Durable, leader-elected distillation:** `skill_distillation_scheduler.py` never skips a conversation and never runs on the request path.
- **Skill packaging:** SKILL.md + optional Python + MCP server with validation (`skills/validator.py`) — the reference keeps skills as JSON text records.

### Gaps & Opportunities (by impact)
1. **D1** — the extractor is asked for generic edge cases, blind to task outcome, and keeps no evidence. New gap, one file.
2. **D2** — addition to #23449: measure per consuming model, replay never judge-only.
3. D3, D4 — already tracked (#18165, #14030).

### Specific Code/Files Affected
- `autobot-backend/services/skill_management/skill_extractor.py` — `ExtractedSkill` gains failure mechanisms, an avoid list with reasons, evidence and source conversation ids; the prompt adds the rubric and the task outcome (D1).
- `autobot-backend/services/skill_management/skill_distillation_scheduler.py` — passes the conversation's task outcome to the extractor when one is recorded (D1).
- #23449's gate — per consuming model (D2).

## Linked issues

- #23475 feat(skills): the skill extractor asks for generic edge cases and is blind to task outcome — extract failure mechanisms, an avoid list and provenance
- #23449 feat(skills): a skill activates with no evidence it helps — gate activation on a held-out eval score, unmeasured never passes (addition: gate per consuming model, never judge-only)
