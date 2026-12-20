# Validation-gated optimisation of agent skill documents

Research note on a reference work: a vendor research group's text-space optimiser that trains a Markdown skill
document for a frozen agent with bounded edits behind a held-out validation gate, plus a nightly offline loop that
mines a user's past sessions into gated, review-then-adopt skill proposals.

## Source Analysis: the reference work

### What It Is
A text-space optimizer that treats a Markdown **skill document** as the trainable state of a frozen LLM agent. A separate optimizer model turns scored rollouts into bounded add/delete/replace edits; an edit is kept only if it strictly improves a held-out validation score. Output is a deployable `best_skill.md` (300–2,000 tokens) with zero extra inference-time calls. Two products: (1) the research trainer (its trainer package, six benchmarks, chat backends and exec backends that drive third-party coding-agent CLIs) and (2) **the reference nightly loop** (its nightly package, preview), a nightly offline loop for local coding agents: harvest past session transcripts → mine recurring tasks → replay → consolidate behind a held-out gate → stage a proposal for human adoption. Plugins for several third-party coding agents, one via MCP.

### Architecture & Key Patterns
- **DL analogy as the design spine:** rollout = forward pass, reflect = backward (edit patches), aggregate = merge similar patches, select = top-k clip by a *textual learning rate* with cosine/linear/constant schedulers, update, gate = validation. Epochs, minibatches, train/selection/test splits (`data/*_split/`).
- **Strict validation gate** (hard/soft/mixed score); separate `current` and `best` snapshots; rejected-edit buffer.
- **Epoch boundary:** *slow update* (longitudinal compare of previous vs current skill on the same samples → improved/regressed/persistent-fail/stable buckets → guidance, to counter cross-epoch forgetting) and *meta-skill memory* (cross-epoch strategy notes fed back into reflection).
- **Protected machine-owned regions** in the skill doc (`SLOW_UPDATE_START/END`, `APPENDIX_START/END`) that normal edits cannot touch.
- **Pluggable backends/benchmarks:** a backend module per provider, a package per benchmark (adapter, loader, scored rollout, YAML, seed skill); `openai_compatible` backend for any Chat Completions endpoint.
- **The nightly engine** has zero dependency on the trainer (gate vendored); SessionEnd hook only appends a marker — never runs the optimizer or spends budget in-session.
- Config: YAML base + per-benchmark overrides + feature files (`configs/features/soft_gate.yaml`). Optional web dashboard (loopback by default, auth required when exposed).

### Notable Implementation Details
- **Optimizer feedback boundary:** raw judge evidence (`fail_reason`, `judge_rationale`) is kept for audit only; reflection consumes a separate semantic `optimizer_feedback` projection. For rule judges the mined check's human description is used (a description that copies its regex is rejected); for non-rule judges a fixed generic message is used, fail-closed — prevents verifier leakage / reward hacking where the skill learns to imitate the checker.
- **`gate_no_regression`** (opt-in): every validation task must keep or improve its score; a missing or non-finite task score blocks the candidate.
- **`gate_edit_ablation`** (opt-in, report-only): leave-one-out replay per accepted edit, run strictly after all decisions so it can never change an outcome or consume budget a decision needs; the docs explicitly warn the rows are selection-biased and not causal.
- **Nightly token budget** checked before each step (`max_tokens_per_night`, default 400k); skipped steps listed in the report; a skipped final replay reuses the already-complete replay of the same skill rather than deciding on partial evidence.
- **Evidence log** (`evidence.jsonl`) with best-effort-redacted, per-field-truncated prompts/replies; reviewable workflow: harvest → inspect/redact → mark `"reviewed": true` → replay.
- Per-source harvest filters exclude tool arguments/outputs and reasoning; secret-shaped strings redacted "as defense in depth, not a guarantee".

### Strengths
- Rigorous, reproducible discipline (splits, gate, schedulers, ablations, offline reproducibility guide, released checkpoints in `ckpt/`).
- Gate makes the worst case bounded; docs are unusually honest about noise (±1–2 pts single-seed) and where gains vanish (saturated/noisy tasks).
- Review-then-adopt staging instead of auto-applying skill changes.
- Verifier-leakage boundary is a genuinely subtle, well-reasoned safeguard.
- Artifact is plain Markdown, model-agnostic, transfers across harnesses.

### Weaknesses / Limitations
- Needs **recurring tasks with a checkable correctness signal**; open-ended work gets little.
- Cost: every candidate needs validation replays (N edits → up to N more with ablation); budget is soft (a started step always finishes).
- The nightly loop sends transcript-derived excerpts to the chosen provider; outbound prompts "not guaranteed secret-free".
- Single-seed headline results; self-reported "best or tied-best in all 52 cells".
- Monolithic trainer (its trainer module ~129 KB, `scripts/train.py` ~43 KB).
- Preview status for the nightly loop; interfaces and defaults may change; current default slow-update is *ungated* (differs from the paper's gated mode).

### Visible vs Hidden Metrics
- **Visible:** +23.5 / +24.8 / +19.1 pts average no-skill lift on one frontier model (direct chat / two agentic CLI harnesses); 52/52 cells best or tied; nightly loop: deficient seed skills 0.00 → 1.00 on a third-party eval set, a QA benchmark +3.1 to +5.6 pts. All **self-reported**; single seed. Lifts are versus *no skill*, which flatters the number against a hand-written skill baseline.
- **Hidden:** (1) eval-set construction is the real work — without good recurring tasks and judges nothing trains; (2) replay spend recurs nightly; (3) privacy — harvested transcripts leave the machine; (4) skill drift and review load — every staged proposal needs a human to read it; (5) judge quality caps everything, and the generic fail message for non-rule judges deliberately throws away signal.
- **Weighing:** worth it where tasks repeat and are machine-checkable (structured extraction, routing, tool-use recipes). For one-off or open-ended work the eval-set and review costs outweigh the gain. The gate + staged-review discipline is valuable on its own, even without the optimizer.


## AutoBot Comparison: the reference work → AutoBot

Audited against `origin/main` @ 0c1a407698, 19.12.2026.

### What We Can Adopt

| # | Candidate | AutoBot target | Already-exists audit | Visible benefit | Hidden cost | Verdict | Effort |
|---|---|---|---|---|---|---|---|
| B1 | **Score-gated skill activation**: a new or changed skill activates only if it beats the current skill (or no skill) on held-out goldens of its task class, strictly, with a per-task no-regression option; a missing score blocks | `autobot-backend/skills/governance.py`, `skills/promoter.py`, `skills/validator.py`, `autobot-backend/eval/` | `governance.py:60` FULL_AUTO returns `approved=True` with no evidence; `validator.py` checks frontmatter, Python syntax and that the MCP server starts — no behavioural score; `grep -c 'score\|eval'` in governance/promoter: 0; no skill module imports `eval` (`grep -rlE 'from eval\|eval\.(run\|runner\|candidates)'` over `skills`, `services/skill_management`, `api/skills*.py`: 0 files). The eval harness exists (`eval/candidates.py` live replay, `eval/compare.py` refuses non-comparable reports) but has 3 goldens (`eval/golden/`) | a skill that makes the agent worse cannot activate silently; FULL_AUTO becomes evidence-backed | each activation costs live replays; a 3-golden corpus can gate nothing yet (#16115, #16157, #16159); a gate on a noisy judge flaps | **adopt-with-conditions**: gate wired now, enforced per task class only where that class has ≥ an env-backed minimum of goldens; below it the result is "unmeasured", never "passed" | moderate |
| B2 | **Bounded refinement of an existing skill from failure feedback**: an optimizer turns failure patterns into a capped number of add/delete/replace edits, the B1 gate scores the candidate, the result goes to the human approval queue | `services/skill_management/skill_feedback.py`, `api/skills.py` `/{name}/suggestions` | `skill_feedback.get_refinement_suggestions` (lines 151–220) only returns the text "Consider editing skill to address failure patterns: …"; no edit is generated or applied; callers are `api/skills.py` and tests only | skills improve from real failures instead of staying as first written | an LLM editing skills is a new write path → must go through the approval gates (#17038 spirit: proposed, never auto-applied); token spend per pass | **adopt-with-conditions**: edits capped per pass (env-backed), token budget per pass, judge rationale never fed to the optimizer (semantic projection only; generic message when none is safe), machine-owned regions protected, always staged for human approval | moderate |
| B3 | **Recurring-task mining feeds the held-out set** | `services/skill_management/skill_distillation_scheduler.py` | the cross-session pass itself is open as #14030; the delta is that mined recurring requests also become eval goldens for B1, so the gate measures what users actually repeat | the gate measures real workload, not hand-picked cases | mined tasks carry user content into the eval store — redaction and retention apply | **adopt** as an addition to #14030 | trivial (delta) |
| B4 | Full epoch/minibatch training loop with learning-rate schedulers, slow update and meta-skill memory | — | — | the reference's headline lifts | needs large train/selection/test splits per task class and recurring replay spend; AutoBot has 3 goldens; lifts are self-reported vs *no skill* | **rejected-by-hidden-metrics** (revisit once B1 has a real corpus) | significant |
| B5 | Per-edit leave-one-out ablation report | — | — | attribution of which edit helped | N extra replays per accepted candidate; the reference itself warns rows are selection-biased | **rejected-by-hidden-metrics** for now | moderate |

### What We Already Do Better
- **Human-in-the-loop by design:** `skills/governance.py` FULL_AUTO / SEMI_AUTO / LOCKED with approval records and SLM notification; `skill_proposer.py` proposals are off until an SLM policy enables them and `auto_validate` is refused pending a security review (#18367). The reference's staging is local-file review only.
- **Distillation robustness:** `skill_distillation_scheduler.py` is leader-elected (Redis lease) with a durable cursor that never skips a conversation and never runs on the request path; the reference's nightly loop is a single local process.
- **Eval comparability:** `eval/compare.py` refuses to compare reports whose model set, step budget, timeout or corpus fingerprint differ — stricter than the reference's single-seed comparisons.
- **Redaction has one home:** `autobot_shared/secret_redaction.py` with named policies (`docs/developer/REDACTION_BOUNDARY.md`); the reference redacts per-source "as defense in depth, not a guarantee".
- **Skill packaging:** SKILL.md + optional Python + MCP server with validation and dependency resolution (`skills/validator.py`, `skills/dependency_resolver.py`) — the reference's artifact is a single prompt document.

### Gaps & Opportunities (by impact)
1. **B1 score-gated activation** — FULL_AUTO activates with no behavioural evidence today. New gap; children of the eval umbrella #16108 already cover corpus breadth (#16115, #16159) and the self-comparing gate (#16157), which B1 depends on.
2. **B2 bounded, gated, human-approved refinement** — suggestions are text only. New gap; depends on B1.
3. **B3** — addition to #14030.

### Specific Code/Files Affected
- `autobot-backend/skills/governance.py` — activation consults the eval result for the skill's task class; FULL_AUTO requires a pass, an unmeasured class falls back to SEMI_AUTO review (B1).
- `autobot-backend/eval/candidates.py` — a candidate that runs goldens with a given skill set vs the current set (B1).
- `autobot-backend/services/skill_management/skill_feedback.py` — failure patterns → bounded edit proposal (B2).
- `autobot-backend/skills/promoter.py` — writes only after approval of a gated candidate (B1/B2).
- `autobot-backend/services/skill_management/skill_distillation_scheduler.py` — mined recurring requests also emitted as golden candidates (B3, under #14030).

## Linked issues

- #23449 feat(skills): a skill activates with no evidence it helps — gate activation on a held-out eval score, unmeasured never passes
- #23450 feat(skills): skill feedback stops at a text suggestion — propose bounded, gated refinement edits to the approval queue
- #14030 feat(skills): distillation reviews one conversation at a time — recurring requests are structurally invisible (addition: recurring requests become golden candidates)
