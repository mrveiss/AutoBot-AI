# Issue Closure Verification Gate

**NEVER close an issue without 100% verification. Issues remain OPEN until ALL acceptance criteria are proven met.**

PR bodies use `Refs #N`, never `Closes/Fixes/Resolves` (auto-close fires at merge, before any closure comment exists); close as a separate step after each AC is ticked with code evidence from origin/main ([OWNER_RULES.md](OWNER_RULES.md) row 35).

A PR opened before row 35 can still carry `Closes #N` and auto-close an issue at merge. Whoever merges it checks every issue the merge closed, then either ticks each AC with code evidence and posts the closure comment, or reopens the issue; no hook does this after merge (`pipeline-scripts/check-issue-close-refs.sh` runs before a close only) (#22900).

## The Three Mechanical Gates (#11599 — post-mortem of #6828/#8082)

These compare the delivery against the ORIGINAL ISSUE BODY — implementation health (tests pass, modules have callers) is necessary but not sufficient.

1. **Verbatim ACs.** The closure comment quotes the original issue-body acceptance criteria verbatim, one per line, each followed by evidence or an explicit `❌ NOT met → follow-up #X`. Never restate/paraphrase what was shipped — an AC that can't be quoted-and-checked can't be silently rescoped.
2. **Dangling-reference grep.** Before `gh issue close N`, run:
   ```bash
   pipeline-scripts/check-issue-close-refs.sh <N>
   ```
   Forward-tracking references (`tracked in #N`, `TODO(#N)`, `deferred to #N`, wrapped across lines included) **block closure** until a real follow-up issue exists and each reference is updated. Historical mentions pass. Also eyeball the credited PR diff for `#N`. Exit 1 ⇒ do not close.
3. **No partial close.** A bundled/multi-issue PR closes N only after the FULL AC set of N is ticked with evidence. If a PR delivers a subset: check off the delivered subtask on the issue and either leave it open or name the follow-up issue number in the same comment. Riding along on a bundle's momentum never closes an issue.
4. **Merged ≠ delivered (#12959).** A fix whose only home is a file the runtime never applies is not delivered. Before closing an issue whose fix lands in `autobot-slm-backend/ansible/roles/`, name the task in `playbooks/update-all-nodes.yml` that applies it — `include_role` (with `tasks_from` if partial) or a bare `roles:` entry. No such task ⇒ the builtin updater cannot deliver it and the issue stays open. #12777, #12886 and #12907 were each closed against a green merge and were still absent from every host weeks later; the playbook's `[PLAY 2] Verify | …` assertions now fail such a run instead of reporting success.

5. **Worktree evidence (#13879).** Before `gh issue close N`, run:
   ```bash
   scripts/verify-done.sh --branch <branch>        # full gate
   scripts/verify-done.sh --leftovers-only         # evidence report
   ```
   Gates [1]-[4] (clean tree, non-integration branch, PR merged, commits in base) exit 1 on failure. Section [5] **reports evidence and never instructs a removal** — it prints, per worktree, the landed verdict, merged PR, uncommitted count, ignored-file count, index bits and lock state, and marks candidates. **You decide whether to remove; the tool does not.**

   That split is deliberate. Seven review rounds found thirteen ways to produce a false "this has landed, remove it", and every one of them was harmful only because the output was an imperative. A wrong "keep" costs disk; a wrong "remove" costs work that exists nowhere else. The tool also cannot see everything a removal destroys: `git status` is *specified* to ignore `assume-unchanged`/`skip-worktree` entries, and `git worktree remove` uses the same blind check — so a worktree can hold uncommitted work, report clean, and be deleted with rc=0 (verified). Ignored files (`.env`, `data/.slm_keys`) are invisible to it too. Hence the counts are reported and the judgement is yours.

   Before removing a candidate: inspect its ignored files, check the index bits, and `git worktree unlock` rather than `remove -f -f`.

## Before Closing an Issue

1. **Read the issue description fully** — identify ALL acceptance criteria (stated and implicit)
2. **Find the merged commit(s):** `git log --all --grep="<issue-number>"`
3. **Verify each acceptance criterion:**
   - Is the feature/fix actually implemented? (check diff)
   - Does it work correctly? (test output, curl, UI verification)
   - All edge cases handled? (review code, error handling)
   - Tests passing? (CI is the gate; local checks: [OWNER_RULES.md](OWNER_RULES.md) row 32)
   - Documentation updated if needed?
   - **Integration check (#6836 gate):** for every NEW module added, at least one production caller must import it:
     ```bash
     ./pipeline-scripts/check-new-module-callers.sh
     ```
     Exits 0 if all new modules have callers, 1 if any have zero callers. **Zero callers ⇒ closure blocked**, even if tests pass.
   - **Deliberate-deferral override:** if a new module is infrastructure-only by design, file a follow-up wire-in issue first, then:
     ```bash
     echo "#NNNN" >> .wiring-deferral.txt
     ./pipeline-scripts/check-new-module-callers.sh --allow-deferral .wiring-deferral.txt
     ```
     Document in closure comment: `### Wire-in deferred to #NNNN`

4. **Document the proof:**
   - Commit hash(es) + commit messages
   - `✅ Criterion 1`, `✅ Criterion 2`, etc.
   - Evidence: test output, curl response, screenshot, or CI check reference

5. **Close with proof comment** (Gate 1: criteria are QUOTED VERBATIM from the issue body, not restated):
```bash
gh api repos/mrveiss/AutoBot-AI/issues/<number>/comments -f body="✅ Closed with proof of implementation

**Commit(s):** <hash1> (<msg1>), <hash2> (<msg2>)
**Gate 2:** \`check-issue-close-refs.sh <number>\` → clear

**Acceptance Criteria (quoted verbatim from issue body):**
- \"<exact AC text from issue>\" — ✅ evidence here
- \"<exact AC text from issue>\" — ✅ evidence here
- \"<exact AC text from issue>\" — ❌ NOT met → follow-up #XXXX"
```

---

## Discovery Issues (File During Every Task)

While implementing, if you notice **any** bug, inconsistency, dead code, missing test, hardcoded value, or tech debt NOT part of the current issue — file a GitHub issue immediately. Never add a TODO comment instead.

**Then fix it if it is in scope.** Rule 6 in [`CLAUDE_RULES.md`](CLAUDE_RULES.md) is the governing rule: a pre-existing bug in a file you are already modifying gets fixed in the same PR, with the tracking issue for visibility. File-and-move-on applies to what is genuinely out of scope — unrelated bugs far from the change, and anything needing an architecture decision or a wide blast radius.

```bash
gh issue create --title "discovery(<area>): <what you found>" --body "..." --label "tech-debt"
```

**Before closing any issue:** confirm all gaps noticed during implementation have been filed. This is mandatory.

**Why:** Gaps noticed inline and not filed are permanently lost. Discovery issues are the primary source of the issue backlog.

---

## Examples

❌ **Incomplete closure (avoid):**
- "Fixed in PR #1234" (no proof of acceptance criteria)
- Closing based on PR status alone (PR merged ≠ issue resolved)
- No test output or verification

✅ **Complete closure:**
- Commit hash + all criteria verified + test output attached
- Feature tested end-to-end in dev environment
- All edge cases documented as handled
- Follow-up issues filed for any gaps found

---

## If ANY Criterion Not Met

- **DO NOT close the issue** — leave it OPEN
- Comment: `⚠️ Criterion X not met: <reason>`
- File follow-up: `discovery: <gap found>`
