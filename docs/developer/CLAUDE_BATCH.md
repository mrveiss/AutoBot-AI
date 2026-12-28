# Batch Execution & Parallel Agent Rules

## Batch Execution Default

When the user says "implement all X-labeled issues", "fix all Y bugs", or "run `/autobot-dev-skills:lifecycle batch-implement` on Z" — **launch immediately without asking for scope clarification.**

Default behavior:
- Batch size: 3 agents max per round (API rate limit)
- All issues get their own worktree: `.worktrees/issue-XXXX/`
- Main session stays on `main` — never switches
- Agents commit locally; main session pushes and creates PRs
- After each batch: review, hand each PR number and head to the PR coordinator (it alone lands; OWNER_RULES row 33), file discovery issues, then next batch

**Do NOT ask:** "Which issues?", "Parallel?", "How many?" — just run the pre-flight checklist and start.

**Only stop** if: specific issue has unresolved dependencies, architectural decision needed, or pre-flight finds a problem.

**Push, never hold (#19397):** push finished work rather than holding it local-only. How many PRs may be open is set by the open-PR throttle and the freeze register ([OWNER_RULES.md](OWNER_RULES.md) rows 38 and 40). Landing throughput is governed by merge trains and the CI slots.

**Domain schema files (resolved #5799):** Parallel batches targeting different domain files can run concurrently without conflicts — see `schemas_terminal.py`, `schemas_analytics.py`, `schemas_agent.py`, `schemas_system.py`, `schemas_workflows.py`, `schemas_code.py`.

---

## Pre-Implementation Validation

**Run the canonical pre-flight first:** [`CLAUDE_GIT.md`](CLAUDE_GIT.md) "Pre-Flight
Checklist", all 8 steps — batch work is exactly the case where steps 5-8 apply.

**Then the batch-specific additions:**

1. No stale worktree already claims `.worktrees/issue-<number>/` — inventory it; never
   clobber or reuse another session's tree
2. Issue preconditions resolved (blockers named in its Implementation Order have landed)

---

## Parallel Agents Strategy

1. **Main session stays on `main`** throughout — never switches
2. **Agents work in isolated worktrees** — no cross-contamination
3. **Batch size: 3 implementation agents max** — avoid API rate limiting (529 errors), wait between batches. The cap is on *implementation* agents; read-only Haiku sweeps are cheap and may fan out wider
4. **Agents commit locally only** — do NOT push; main session handles all pushes
5. **After each batch:** `/autobot-dev-skills:lifecycle batch-implement` auto-detects failures:
   - API 529 → wait 60s, retry
   - Merge conflicts → merge main, retry (never rebase a pushed branch)
   - Already resolved → skip
   - Agent crash → retry up to 3 times
   - Only escalate unresolvable issues

---

## Which Tier Runs the Batch

Every agent definition in the `autobot-dev-skills` plugin declares its own tier — read it there, never
restate it here. Two rules govern dispatch:

- **An agent with no `model:` in its frontmatter inherits the session model**, so a mechanical
  agent dispatched from an Opus session bills at Opus rates. Unpinned is a bug, not a default.
- **The batch's mechanical scaffolding is Haiku work** — the pre-flight sweep, per-issue
  "already resolved?" checks, per-PR CI verdicts, the leftover audit. Fan those out to Haiku
  in parallel; keep the implementation itself on the tier its agent declares.

When delegation pays (and when it does not) is defined once in
[`CLAUDE_WORKFLOW.md`](CLAUDE_WORKFLOW.md) "Agent Delegation".

---

## Sub-Agent Permission Enforcement (CRITICAL)

Sub-agents without Bash permissions cannot complete git operations and stall mid-batch.

**Required tools for every implementation agent:** `Bash, Read, Edit, Write, Grep, Glob`

**Every agent prompt MUST include:**
> "You have Bash, Read, Edit, Write, Grep, and Glob permissions. If you lose Bash permissions at any point, STOP immediately and report — do not retry or work around it."

**Pre-launch check:** Confirm main session has Bash approved — sub-agents inherit from parent.

**On permission failure:** Do not retry the same agent. Report: which agent failed, at which step, what was left incomplete. Main session completes the git operation manually.

**Never escalate privileges (#13090).** A dispatched sub-agent inherits the same "never `sudo`,
never run a service as root" rule as the main session (see `CLAUDE_RULES.md`) — state it
explicitly in the dispatch prompt rather than relying on the sub-agent to have read that doc.
No hook enforces this yet (see `CLAUDE_RULES.md` for why), so the prompt line is the only
thing catching it today.

---

## Headless / Automated Audit

```bash
# Validate all open PRs before merge window
for pr in $(gh pr list --state open --limit 20 --json number -q '.[].number'); do
  /autobot-dev-skills:review pre-merge-validate $pr || gh pr comment $pr -b "❌ Validation failed"
done

# Nightly codebase audit (cron: 0 23 * * *)
/autobot-dev-skills:audit dead-code-audit >> /var/log/codebase-audit.log
```
