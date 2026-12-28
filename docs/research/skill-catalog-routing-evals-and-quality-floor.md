# Skill catalog: routing evals, collision checks and a quality floor

Research note on a reference work: an open, portable pack of agent workflow skills with a test harness around it. Analysis date 2026-12-20.

## Source Analysis: a portable agent-skill pack with a routing-eval harness

### What It Is
A mature, actively maintained catalog of ~26 Markdown skills covering the software lifecycle (define, plan, build, verify, review, ship), plus reviewer personas, shared checklists, lifecycle slash commands and thin adapters for several agent hosts. The skill text is generic; the distinctive part is the evaluation and lint harness that measures whether each skill fires when it should and stays quiet when it should not.

### Architecture & Key Patterns
- **One portable core, thin host adapters.** Skills live in one directory; each host gets only a wrapper in its native discovery path. Shared checklists are copied into each skill by a sync script that CI verifies, so a single installed skill is self-contained.
- **Fixed skill anatomy:** frontmatter (`name`, `description` ≤1024 chars and required to contain a "use when" trigger), then Overview → When to Use → Process → Rationalizations (excuse/rebuttal table) → Red Flags → Verification; ≤500 lines, heavy material in on-demand references.
- **Three eval tiers:** (1) structural lint in CI; (2) deterministic trigger/routing check in CI — stemmed TF-IDF over descriptions, positive prompts must rank their skill top-k, negative prompts must not, near-colliding descriptions fail, with a rank-1 floor; (3) behavioral, on demand — headless agent in a throwaway git repo with fixtures, user settings stripped, trace fenced as untrusted and graded by an LLM against `expectations[]`, with record/regrade so a changed rubric is re-graded without regenerating.
- **Two-arm plugin evals:** paired `fires` / `stays-quiet` cases scored with and without the skill pack, reporting the delta the skill adds.
- **Append-only ledger of rejected description changes**, with before/after scores, so nobody re-tries a measured failure.

### Notable Implementation Details
- Description wording is tuned by measurement. The recurring lever: state that the skill applies even when the code or diff is pasted inline and the answer looks obvious — the case where the model answers directly and skips the procedure. Adjacent must-not-fire prompts are held at zero while the clause is tuned.
- Reported numbers are pinned to agent-CLI version and model, because the router changed under an unchanged description.
- Graders are themselves validated: a judge strict enough to fail both arms hides what the skill adds, so the judge grades the step the baseline skips.
- **Quality floor guard:** a diff-scoped check for the cheap roads to green — threshold lowered, test skipped/deleted or assertions stripped, new suppression comments, stubs/empty catch/TODO, new undiscussed exception. Checks are ranked by circularity (external tool > project rule > own test suite), with at least one external check required.
- **Artifact-without-claim review:** the adversarial reviewer receives the artifact and the contract, never the author's conclusion, to avoid agreement bias; the loop is bounded.
- A WebFetch cache that revalidates with the origin (ETag / If-Modified-Since) on every reuse, so a cached page is only served after a fresh 304.

### Strengths
- Treats trigger accuracy and cross-skill collisions as CI-checked properties instead of guesswork.
- Hardened behavioral evals (settings isolation, untrusted-trace fencing, record/regrade, failure artifacts kept).
- Consistent rationalization/red-flag format.

### Weaknesses / Limitations
- The CI routing check is lexical; the live router can disagree with it.
- Behavioral fire rates are stochastic and expire with each CLI/model update.
- Content is generic and web/JS-leaning.
- The behavioral executor is not sandboxed by itself; it needs a container.

### Visible vs Hidden Metrics
- **Visible:** large adoption and per-clause fire-rate gains (self-reported, but with method, pinned versions and run counts).
- **Hidden:** token cost and containment for behavioral evals; numbers that age; a second process layer and double routing if the pack is adopted wholesale on top of an existing catalog.
- **Weighing:** the skill content mostly overlaps an existing catalog and loses on hidden cost; the harness (routing evals, collision detection, fire/stays-quiet pairs, floor guard) is the adoptable part at moderate cost.

## AutoBot Comparison: reference work → AutoBot

Scope (owner): both the development skill catalogs (the two Claude Code plugins) and the AutoBot product's own skill system. Audits read on `origin/main` 2026-12-20 unless noted.

### What We Can Adopt

| # | Pattern | Applies to | Already-exists audit | Visible benefit | Hidden cost | Verdict | Effort |
|---|---|---|---|---|---|---|---|
| A1 | Golden-prompt routing eval: positive prompts must rank the expected skill first, negative prompts must not, with a rank-1 floor in CI | Product: `autobot-backend/skills/builtin/skill_router.py` (`_build_candidates`, `_pick_winner`), `autobot-backend/services/skill_management/skill_ranker.py` (`rank_skills`) | `skill_router_test.py` tests scoring math and mocked rerank only; `tests/test_skill_ranker.py` covers cosine, cache and filtering; `autobot-backend/eval/golden/` has 3 goldens, none for routing. #23449 gates activation on whether a skill *helps*, not on whether it is *picked* — distinct | Routing regressions show up when descriptions, weights or the embedding model change | A golden set to curate; the LLM-rerank step needs a recorded or stubbed answer to stay deterministic in CI | adopt — keyword and embedding tiers deterministic in CI, rerank tier on demand | moderate |
| A2 | Description collision check plus metadata lint (description length cap, required "use when" trigger) at register/validate time | Product: `autobot-backend/skills/validator.py:95` (presence-only today), `skills/registry.py` `_parse_skill_md`, `prepared_facts.py` `SkillRoutingIndex` | Only name clashes are resolved (`registry.py:79`, trust order); no overlap or length check found in validator, manifest_parser, models or registry | Hub and generated skills cannot shadow a builtin by near-identical wording; the router gets separable descriptions | Lexical check only — false positives on legitimately related skills; must warn, not block, for external hub skills | adopt-with-conditions (warn for hub, block for builtin) | trivial–moderate |
| A3 | Description lint plus two-arm fire/stays-quiet plugin evals | Dev: `AutoBot-AI-Claude-dev-skills` (5 router skills, 7 agents) and `Claude-Dev-Skills` (6 router skills) | Neither repo lints frontmatter; the only cross-skill tool is `coding/scripts/skill_overlap.py` (body-paragraph difflib, skips frontmatter); no `evals/`, no `claude plugin eval` cases, no `.github/` CI | The router skills are entered by description alone — measured fire rates replace guesswork on wording | Behavioral runs spend tokens (weekly limit) and drift with CLI version; only 5–6 skills, so collision risk is low | adopt-with-conditions: free lint in pre-commit now; plugin evals only for the lifecycle/review routers, on demand, numbers pinned to CLI+model | trivial (lint) / moderate (evals) |
| A4 | Quality-floor diff guard: new suppressions, deleted tests, lowered thresholds, stubs/empty except | Dev CI in the AutoBot repo: `repo_tests/`, `.pre-commit-config.yaml`, ratchet family (`_ratchet_base.py`) | Covered: blanket skips need reason (`blanket_skips_carry_a_reason_test.py`), skip allowlist, return-instead-of-assert, empty test bodies with a shrinking budget, `nosec B615` registry. Missing: general `noqa` / `type: ignore` / `eslint-disable` / `nosec` ratchet, deleted-test detection, threshold-lowering outside specific ratchets, empty `except`/stubs in production code. #16180 is about guards' own exemption markers — adjacent, not this | Closes the cheapest roads to green that agents take | New baselines to freeze; must follow the ratchet doctrine, not a second mechanism | adopt-with-conditions (extend the existing ratchet base, one detector per move) | moderate |
| A5 | Revalidating fetch cache: on a cache hit with stored validators, send a conditional GET (ETag / Last-Modified) and serve cached content only on 304 | Product: `autobot-backend/web_fetch/cache.py` (fixed TTL `AUTOBOT_WEB_FETCH_CACHE_TTL`, default 24h) | No ETag / If-None-Match / If-Modified-Since in `web_fetch/`, `tools/`, `services/research`, `autobot_shared` | Fresh content without refetching unchanged pages; stale-within-TTL answers disappear | One round-trip per hit (latency); many origins send no validators, so TTL must stay as fallback; the conditional request must go through the guarded fetch | adopt-with-conditions | moderate |
| A6 | Artifact + contract, never the claim, for the adversarial reviewer | Dev: `review/references/review-fleet.md` finders (already withhold the PR body) — add the issue ACs as the contract. Product: `autobot_shared/verifier_prompt.py:72-73` passes the agent's stated reason | Fleet finders get file list and angle, no contract; the pre-action verifier includes the reason | Less agreement bias; finders judge against ACs, not against nothing | For pre-action verification the reason carries real intent context; removing it blind could raise false blocks | adopt for the dev fleet; product verifier: measure first (A/B on the existing eval harness) before changing | trivial (dev) / moderate (product) |

### What We Already Do Better
- **Product routing is richer than lexical:** keyword weighting (name 3, tags 3, tools 2, description 1, `skill_router.py:49-76`), then an LLM rerank of the top 5, plus embedding ranking for prompt context (`skill_ranker.py:175`). The reference work's CI routing check is TF-IDF only and admits the live router disagrees with it.
- **Missing-skill path:** the product router builds a skill when nothing scores (`skill_router.py:254`); the reference work has no equivalent.
- **Trust-ordered conflict resolution** for skill names across sources (`registry.py:79`, tested in `registry_conflict_test.py`).
- **Test-integrity guards are deeper** in the test-suite area than the reference floor guard: skips need a reason and issue, a skip allowlist, empty-test budget that only shrinks, return-instead-of-assert detection.
- **Pre-action verification of agent tool calls** (#10547, `pre_action_verifier_guard.py`), which the reference work does not have at all — its doubt loop is a skill the agent may or may not follow.
- **Router-plus-references skill shape** in the dev plugins (SKILL.md 12–42 lines, depth in `references/`) is already the progressive-disclosure pattern, tighter than the reference work's 200–350-line skills.

### Gaps & Opportunities (by impact)
1. A1 — the product has no measure of routing correctness at all; highest impact because every skill call depends on it.
2. A4 — general suppression and deleted-test ratchet in the AutoBot repo.
3. A2 — collision and description lint for product skills, especially hub and auto-generated ones.
4. A5 — revalidating fetch cache.
5. A3 — description lint and plugin evals in the two dev-skill repos.
6. A6 — contract-not-claim review input.
Golden sets from A1 should feed #23449 (activation gated on held-out evals) so there is one golden store for skills, not two.

### Rejected by hidden metrics
- Adopting the skill pack wholesale: overlaps the existing catalogs, adds a second router (the reference work itself warns against a double router on hosts with native routing) and rule conflicts.
- Session-start router injection hook: double routing on Claude Code.
- Multi-host adapters: no consumer outside Claude Code here.
- Per-skill copies of shared checklists: duplication the dev catalogs deliberately avoid (`skill_overlap.py`).

### Specific Code/Files Affected
- `autobot-backend/skills/builtin/skill_router.py`, `autobot-backend/services/skill_management/skill_ranker.py`, new routing goldens beside `autobot-backend/eval/golden/` (A1).
- `autobot-backend/skills/validator.py`, `autobot-backend/skills/registry.py` (A2).
- `AutoBot-AI-Claude-dev-skills`: `scripts/precommit/`, new `evals/plugin/` cases; `Claude-Dev-Skills`: same (A3).
- AutoBot repo `repo_tests/` + `_ratchet_base.py` detectors (A4).
- `autobot-backend/web_fetch/cache.py` and its fetch call site (A5).
- `review/references/review-fleet.md` in the dev plugin; `autobot_shared/verifier_prompt.py` after measurement (A6).

## Linked issues

- #23484 Umbrella: skill routing measurement, review-input and quality-floor gaps from a skill-catalog audit
- #23485 feat(skills): nothing measures whether a request reaches the right skill — golden routing set with a rank-1 floor in CI
- #23486 feat(skills): two skills with near-identical descriptions both register — collision check and description lint at validate time
- #23487 ci(guards): new noqa/type-ignore/eslint-disable/nosec, deleted tests and lowered thresholds pass unnoticed — quality-floor ratchets
- #23488 feat(web_fetch): cache serves changed pages stale for 24h and refetches unchanged ones — revalidate with ETag/Last-Modified
- #23489 research(agent): pre-action verifier sees the agent's stated reason — measure claim-blind vs reason vs contract before changing the prompt
- mrveiss/AutoBot-AI-Claude-dev-skills#254 feat(skills): skill descriptions are unchecked and untested — description lint plus fires/stays-quiet plugin evals
- mrveiss/AutoBot-AI-Claude-dev-skills#255 feat(review): fleet finders judge the diff against no contract — pass the issue ACs, keep withholding the PR body
- mrveiss/Claude-Dev-Skills#56 feat(skills): skill descriptions are unchecked and untested — description lint plus fires/stays-quiet plugin evals
