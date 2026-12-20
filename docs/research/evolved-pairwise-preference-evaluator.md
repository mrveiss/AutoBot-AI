# Evolving an LLM-judge evaluator from pairwise human preferences

Research note on a reference work: a vendor research group's method that revises an interpretable, pointwise
LLM-judge evaluator (task sheet, observation fields, preference rules) from pairwise human preferences, behind
statistical change checks and selection-corrected validation.

## Source Analysis: the reference work

### What It Is
A research tool that **evolves an LLM-judge evaluator** for open-ended outputs from pairwise human preferences, with model weights frozen. Input: a domain seed evaluator spec (JSON) plus labelled preference pairs. Output: a reusable evaluator spec (`final.json`) that scores **one** output at a time with no pairwise call at scoring time. Reported: agreement with held-out human judgments 61.5% → 69.6% averaged over 19 domains (slides, web pages, images/3D, summarisation, QA, translation, dialogue, research ideas…), claimed ahead of three other prompt/skill optimisers. Also ships preference mining (which pairs to ask humans about) and critique-guided revision of outputs.

### Architecture & Key Patterns
- **Evaluator = three interpretable parts:** (1) a *task sheet* extracted from the task alone (category, style, required elements), shared by every candidate for that task; (2) *observations* — fields with defined discrete levels (e.g. `missing_major_elements: 0/1/2/3+`) the judge records about one output; (3) a *preference program* (`program.py`): rules mapping observed levels to small utilities on fixed shapes (monotone, peaked, worst/best-level-only, one value), optionally conditioned on task-sheet fields, with a `decisive` tier (×1000). Score = sum of utilities; it prints as a readable preference profile.
- **Depth-first search over hypotheses about where the evaluator is wrong** (`evolve.py`): three direction kinds — *reweight* (fit all strengths on FIT), *discover* (explain 300 FIT disagreements → write 24 candidate questions → keep those passing both checks → weigh the pool), *correct* (one new/revised rule or field for an error class a residual analysis points to).
- **Two checks per step:** **M — implemented?** (does the evaluator now make the stated distinction case by case; for *correct*, a blind second reader must agree with the judge on the cited examples) and **G — does it help?** (`verify.py`: among decisions the change alters on CHECK, one-sided sign test better > worse, positive vote-weighted gain, and no significant harm outside the direction's class).
- **W / R / B versions:** working, reference (rollback), best-by-validation. Confirm (`W=R=C`), stage (`W=C`, bounded), roll back (`W=R`).
- **Task-disjoint splits:** FIT / CHECK / CONFIRM (default 1500/1000/1500 pairs), split by task so no task leaks across.
- **Selection-aware validation:** the k-th selection on the same CONFIRM set must clear `z ≥ Φ⁻¹(1 − α_c/k)` — a multiple-comparisons correction so repeatedly trying candidates on one validation set does not select luck.
- **Attempt records** (`records.py`): every attempt's change, both checks, and whether the distinction predicts rater choices beyond the existing score margin; the agent reads this history, and a rule the evidence went against is refused if re-proposed unchanged.
- chat-completions-compatible JSON-schema client with an on-disk cache (`llm.py`); concurrency cap env var; offline tests with a simulated model.

### Notable Implementation Details
- **Disagreement-based preference mining** (`mining.py`): signals choose *which pairs to ask about*, not which wins; selects pairs where signals disagree on the same quality dimension plus random anchor pairs; blinded questions, adjudication. Paper: 37% more decisive labels than random at the same budget (324 vs 236 of 400).
- **Ordering-only metric:** a decision earns the share of raters agreeing (0.5 for a tie); widening a gap without changing the decision earns nothing — resists score inflation.
- **Bootstrap intervals clustered by input**; gains reported with 95% CIs; honest null result shown (web-page-from-screenshot with 471 pairs: .709 → .709, "expect validation to keep the seed").
- **Critique-guided revision** (`scripts/refine.py`): the evaluator names the observed levels that cost the most score with the task facts they refer to; a generator revises the output.
- `scripts/trim.py` prunes the evolved evaluator.

### Strengths
- Statistically careful: task-disjoint splits, sign test with collateral-harm check, clustered bootstrap, multiple-selection correction.
- Interpretable, auditable output — a rule table, not an opaque prompt.
- Scoring is pointwise, so it deploys as a cheap single-output judge / reward signal.
- Explicit rollback and refusal of re-proposed rejected rules prevents oscillation.
- Honest about data needs and null results.

### Weaknesses / Limitations
- **Data-hungry:** defaults assume thousands of labelled pairs; with a few hundred, validation keeps the seed.
- Needs a hand-written seed evaluator per domain (only one example shipped: text-to-image).
- Learns what *these* raters prefer — rater bias is encoded, not removed.
- Early research code: 87 stars, no release, one large proposer module (`propose.py` ~41 KB), test suite ~58 KB in one file.
- Requires a JSON-schema-capable endpoint (and image input for visual domains); outputs and tasks are sent to the configured provider.
- Comparison numbers are self-reported, single runs per domain.

### Visible vs Hidden Metrics
- **Visible:** 61.5% → 69.6% average held-out agreement over 19 domains; per-domain gains +6.6 to +14.1 pts with CIs; 37% more decisive labels from mining; reported ahead of three competing optimisers — all **self-reported**.
- **Hidden:** (1) labelling cost — the method's value is gated on collecting ~4,000 human pairwise labels per domain; (2) a seed evaluator must be authored and maintained per domain; (3) judge-model calls per observation field per output at scoring time (cached, but many fields × many outputs); (4) the evolved evaluator overfits to its rater pool; (5) provider egress of every output scored.
- **Weighing:** valuable where a team already has (or can cheaply mine) pairwise preferences at scale and needs a trustworthy, explainable judge — e.g. as the grader inside a skill/prompt gate. Without a preference corpus the visible gains are unreachable; the statistical gate discipline (sign test + harm check + selection-corrected validation) is the separable, data-light part.


## AutoBot Comparison: the reference work → AutoBot

Audited against `origin/main` @ 23605763f1, 19.12.2026.

### What We Can Adopt

| # | Candidate | AutoBot target | Already-exists audit | Visible benefit | Hidden cost | Verdict | Effort |
|---|---|---|---|---|---|---|---|
| C1 | **Judge–human agreement measurement**: per judge type, a held-out human-labelled set; ordering-based agreement (a decision earns the rater share, a tie 0.5) with input-clustered bootstrap CI | `autobot-backend/judges/` (`BaseLLMJudge`, `AgentResponseJudge`, `TaskOutcomeJudge`, `WorkflowStepJudge`, `SecurityRiskJudge`), `autobot-backend/rlm/evaluator.py`, `autobot-backend/eval/` | judges return `JudgmentResult.overall_score` 0–1 against fixed thresholds (`agent_response_judge.py:30-31` `AgentThresholds.QUALITY_THRESHOLD`); `grep -rliE 'agreement\|kappa\|calibrat\|human_label\|inter.?rater'` over `judges`, `eval`, `rlm` → only unrelated hits (`multi_agent_arbitrator.py` consensus between judges, a comment in `task_outcome_judge.py:43`); nothing measures any judge against people | a judge that gates skills (#23449) or routes regenerations (`chat_workflow/graph_routes.py:15-22`) has a known error rate | labelled sets per judge type must be collected and kept fresh; rater bias is encoded | **adopt-with-conditions**: start with the judges that gate decisions; a judge with no agreement report is "uncalibrated", and #23449 treats its verdict as unmeasured | moderate |
| C2 | **Statistical change gate**: among decisions a change flips, one-sided sign test better > worse, positive gain, no significant harm outside the targeted class; the k-th selection on the same validation set clears a stricter threshold | `autobot-backend/eval/compare.py`; one shared helper in `autobot_shared/` | `compare.py` reports per-model `pass_rate` before/after and category deltas only (`_model_delta`, lines 121–135) — no significance, no harm check, no correction for repeated selection; no `sign_test`/`bootstrap`/`binom` helper anywhere (`grep -rlnE 'def (sign_test\|bootstrap\|wilson\|mcnemar\|binom)'` over `autobot_shared`, `autobot-backend`: 0 files); #13249 wants a significance gate for KB sweeps — a second consumer of the same helper | a skill/prompt/judge change is accepted only when its flipped decisions are significantly better, not on a noisy pass-rate delta | needs enough paired cases to reach significance — with 3 goldens nothing passes, which is the honest outcome | **adopt** — one helper, consumed by `eval/compare.py` (and #13249) | moderate |
| C3 | **Pairwise preference capture from chat** | #19789 (per-answer rating, open, M3) | #19789 adds thumbs up/down per assistant message; message actions today are edit/copy/delete (`ChatMessages.vue` per #19789); no pairwise record anywhere | an edited-and-resent turn or a judge-triggered regeneration yields a natural pair (same request, two answers, one preferred) — the cheapest preference signal | user content enters a labelled store — owner scoping, redaction, retention | **adopt-with-conditions** as an addition to #19789: record pairs where they arise, no new UI | trivial (delta) |
| C4 | **Interpretable judge structure**: task sheet from the task alone + observation fields with discrete levels + rule utilities, instead of one free 0–1 score per criterion | #16133 (LLM-judged quality implemented three times — the one home) | `JudgmentResult` carries `criterion_scores` as floats; `QualityAssessment` is the shared projection (#16133) | auditable verdicts; rules can be fitted from preferences; pointwise and cheap at run time | re-authoring every judge; more judge calls per output (one per field) | **adopt-with-conditions** as an addition to #16133: the canonical quality view admits discrete observation levels, judges migrate one at a time | moderate (delta) |
| C5 | **Refuse a re-proposed change the evidence went against** | #23450 (bounded skill refinement) | #23450 has no attempt history | stops a refiner from oscillating on a rejected edit | small store per skill | **adopt** as an addition to #23450 | trivial (delta) |
| C6 | Full evaluator evolution (depth-first hypothesis search, reweight/discover/correct) | — | — | the reference's +8.1 pts | ~4,000 labelled pairs per domain by default; a seed evaluator per domain; AutoBot has no preference corpus | **rejected-by-hidden-metrics** (revisit once C1/C3 have data) | significant |
| C7 | Disagreement-based selection of which pairs to ask humans | — | — | 37% more decisive labels per budget | needs a pairwise labelling UI and a candidate pool AutoBot does not have | **rejected-by-hidden-metrics** for now | moderate |

### What We Already Do Better
- **Multi-judge consensus:** `judges/multi_agent_arbitrator.py` (agreement-threshold consensus across judges); the reference relies on one judge model plus a blind second reader only in its implementation check.
- **Typed decisions:** code-consumed verdicts go through one typed-decision seam (#17308, closed); position-bias probing is planned (#18990). The reference handles bias only through rater data.
- **Comparability pins:** `eval/compare.py` refuses reports whose model set, step budget, timeout or corpus fingerprint differ — the reference has no equivalent guard against comparing unlike runs.
- **Local-first:** judges run through the `LLMService` provider path including local backends; the reference requires a hosted JSON-schema endpoint and sends every scored output to it.

### Gaps & Opportunities (by impact)
1. **C2 statistical change gate** — the gate #23449 needs is a pass-rate delta today. New gap; one helper, two consumers (`eval/compare.py`, #13249).
2. **C1 judge–human agreement** — no judge is calibrated against people. New gap.
3. **C3 / C4 / C5** — additions to #19789, #16133, #23450.

### Specific Code/Files Affected
- `autobot_shared/` (new stats module) — sign test, input-clustered bootstrap, selection-corrected threshold (C2).
- `autobot-backend/eval/compare.py` — flipped-decision gate with harm check on top of the existing pins (C2).
- `autobot-backend/eval/` + `autobot-backend/judges/` — agreement report per judge type against a labelled set (C1).
- `autobot-backend/judges/__init__.py` `JudgmentResult` / `QualityAssessment` — discrete observation levels (C4, under #16133).
- chat rating path from #19789 — pair records (C3).
- skill refinement from #23450 — attempt history and refusal (C5).

## Linked issues

- #23465 feat(eval): a before/after comparison accepts a change on a raw pass-rate delta — add a sign-test gate with a harm check and repeated-selection correction
- #23466 feat(judges): no LLM judge is measured against people — report per-judge agreement with held-out human labels; uncalibrated verdicts count as unmeasured
- #19789 feat(chat): per-answer rating that feeds the retrieval learner and conversation analytics (addition: record preference pairs)
- #16133 tech-debt(quality): LLM-judged quality is implemented three times (addition: discrete observation levels in the canonical view)
- #23450 feat(skills): skill feedback stops at a text suggestion (addition: refuse re-proposed rejected edits)
