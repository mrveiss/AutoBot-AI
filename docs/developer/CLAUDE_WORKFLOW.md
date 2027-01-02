# AutoBot Operational Workflow (Detail Reference)

> This file contains operational standards, git workflow, deployment, and agent delegation details.
> CLAUDE.md summarizes the key points; read this file when you need the full policy.
> Every status claim below (CI green, work complete, a check failed) follows the
> **Verification** rule in `CLAUDE.md`: paste the command and its output, never assert.

---

## General Workflow

- **No browsers for CLI tasks:** Use `gh`, `curl`, or API calls instead of Playwright/Puppeteer
- **3-command exploration limit:** If 3 commands haven't converged, write a hypothesis first
- **Implementation first — clarify only on genuine ambiguity.** Default to a brief plan (max 10 lines) then implement. When the task *is* ambiguous, state the approach in 3 bullets and wait for confirmation (Rule 4 in [`CLAUDE_RULES.md`](CLAUDE_RULES.md)); inside a `/loop`, post the question with a recommendation and continue instead of blocking
- **Acceptance criteria are ticked ONLY with code evidence — unbreakable.** A tick is a claim.
  Verify the criterion against merged code from base (`git show origin/main:<path>`) and quote
  the file, symbol or count in the comment. Never tick to tidy a closed issue, to match a merged PR,
  or because the work "was obviously done". Unverifiable from the diff → leave unchecked and say why.
- **Issue relationships are native, never prose.** Every child is attached to its umbrella with
  `gh api -X POST repos/$REPO/issues/$UMBRELLA/sub_issues -F sub_issue_id=$(gh api repos/$REPO/issues/$NEW -q .id)`
  and every `Depends on:` with `.../issues/$NEW/dependencies/blocked_by -F issue_id=…`, at filing
  time. The `- [ ]` checklist stays — it carries wave grouping and PR refs the native view cannot.
  Full commands in `/autobot-dev-skills:lifecycle issue` (Step 4). Issue *types* are org-only and unavailable here
- For large features (backend + frontend), complete and commit backend fully first
- Commit completed work incrementally
- If approaching context limit: stop at phase boundary, commit, add GitHub comment with next steps
- **Long analyses go to a file, not the response.** Start every one in a scratch path *outside*
  the repo, written incrementally as produced; the reply is the path plus a short summary.
  Filing an umbrella issue or a design doc is the trigger to move it into
  `docs/research/<topic>.md` (or `docs/audit/`, `docs/design/`) and cross-link it both ways.
  An interrupted or token-capped response must never lose the work

---

## Deployment Architecture

**Deployments are triggered through the builtin updater only** — the code-sync API /
self-update path a user reaches in the maintenance UI. It is the updater that runs the
playbooks below. Invoking ansible or ssh by hand is the banned side-channel: if the builtin
cannot do something, fix that gap (issue + PR) rather than routing around it. The playbook
paths here are for *reading and changing* the deployment, not for running it.

- **Code flow:** GitHub repo → SLM Manager pulls latest → Ansible deploys to fleet nodes
- **Going back:** a chosen earlier commit of `main` is deployed through the same updater (Code Sync > Roll back to an earlier version), never by hand — see `docs/runbooks/CODE_UPDATE.md`
- **Primary playbook:** `autobot-slm-backend/ansible/playbooks/update-all-nodes.yml`
- **Node enrollment:** `autobot-slm-backend/ansible/playbooks/enroll-node.yml`
- **NPU worker role:** `autobot-slm-backend/ansible/roles/npu-worker/`
- **Ownership:** All deployed files owned by `autobot:autobot`
- Never SSH into nodes for manual changes not captured in Ansible
- Playbook changes ship in a PR and reach hosts only through the builtin updater: no hand-run `ansible-playbook` or sync script, `--check` included

---

## Git Workflow

**Pre-commit Self-Healing:**
- PostToolUse hook auto-runs Black + isort + `git add` after `.py` edits
- If pre-commit hook fails: read error, fix, re-stage, retry (max 3) — never `--no-verify`

**CI/Production Parity:**
- CI runs Python 3.14 (deadsnakes PPA) — never use 3.13-only packages
- All nodes: deadsnakes PPA python3.14 venv at `/opt/autobot/<component>/venv`

**Branch Strategy:**
- Always target `main` for PRs unless told otherwise
- Delete remote feature branches after completing work

**Worktree & Branch Cleanup (MANDATORY once the branch's work is merged):**

```bash
git worktree remove .worktrees/issue-XXXX   # NO --force: a dirty tree is unfinished work
git branch -D <branch-name>                 # -D, never -d — see below
git push origin --delete <branch-name> 2>/dev/null || true   # usually already gone
git worktree prune
```

**Use `-D`, never `-d`.** Merge trains keep commits (rule 4), but a solo squash or older history can leave the branch off the base's ancestry, and then `git branch -d` refuses with "not fully merged" — silently aborting
the cleanup. Confirm the merge from the PR (`gh pr view N --json state,mergedAt`), never from
`git branch --merged`, then delete with `-D`. Remove the worktree *before* the branch; a
branch cannot be deleted while a worktree has it checked out.

Bulk: `scripts/cleanup-worktrees.sh --dry-run` then `scripts/cleanup-worktrees.sh`; it removes without `--force`, and a tree git refuses to remove is reported and left

**Pre-flight checks:** [`CLAUDE_GIT.md`](CLAUDE_GIT.md) "Pre-Flight Checklist" is the
canonical list. Steps 1-4 are universal and apply inside your own worktree; steps 5-8 apply
only when dispatching agents or starting batch work.

---

## Session Lifecycle

Sessions can terminate before their PRs merge. **Each session leaves a handoff note in `.notes/` (main checkout root, never a worktree) at end and never sweeps another's worktrees** ([OWNER_RULES.md](OWNER_RULES.md) rules 8, 9). `.notes/` is the ONE handoff mechanism (the `.session/HANDOFF-<branch>.md` handoff is retired, owner decision 2026-11-16); procedure in [`SESSION_END.md`](SESSION_END.md). `.notes/` is gitignored — local working notes, never committed.

**Start of session** (before any task work):
1. `git fetch --prune`, then inventory worktrees (`git worktree list`, `ledger who worktree`). Never sweep: dispose only of a worktree you own whose PR shows MERGED. An orphan (owner session gone) is taken over: finish its work, then reuse it.
2. If step 1 took over an orphan, skip this step and continue in its worktree. Otherwise create your **own** isolated worktree — never two sessions in one checkout:
   `git worktree add .worktrees/issue-XXXX -b issue-XXXX origin/main`.
3. Read the main checkout's `.notes/INDEX.md` if it exists ([`SESSION_END.md`](SESSION_END.md)). If a listed branch is unmerged, decide to continue it (merge base first) or start fresh — never duplicate its work blind.

**End of session** (mandatory — also when blocked):
1. Leave nothing uncommitted; WIP gets a `wip:` commit and a handoff note.
2. Merge latest base, re-run the relevant gates, grep for conflict
   markers (`^<<<<<<< `) before the final push.
3. Push and open/update the PR.
4. Before removing any worktree, write or update the main-checkout `.notes/` note and `INDEX.md` ([`SESSION_END.md`](SESSION_END.md)). Do not commit it; anything a future reader must not lose belongs in the issue or the PR body.
5. Release your ledger claims (`ledger release worktree <dir>`) and remove your worktrees with plain `git worktree remove` (never `--force`) once all work is pushed, landed or not (rule 9). The pushed branch is the takeover point; the worktree is disposable. A tree that refuses to go is reported and left.

**Who disposes of a worktree:** whoever observes the merge. If your PR merges while you are
still running, clean up in the same breath as the merge (worktree, local branch, remote
branch) — a merged PR whose worktree still exists is an unfinished merge. If the session ends
first, it pushes and releases its worktrees; the next session takes over from the pushed branch. An orphan worktree (session gone without ending) is taken over, its work finished, then disposed of. Nobody removes a worktree
whose work is not pushed, and nobody touches another live session's tree.

LICENSE/NOTICE/SPDX headers are read-only during a session — flag concerns,
never edit.

---

## Multi-Agent Safety

- **Never** `git stash` — the stack is shared repo-wide, see [`CLAUDE_GIT.md`](CLAUDE_GIT.md#never-stash-14078)
- Do NOT switch branches unless explicitly requested
- When pushing, `git pull` (fast-forward) or merge; never rebase or force-push a pushed branch
- "commit" = YOUR changes only; "commit all" = everything in grouped chunks
- Prefer incremental `Edit` over full file `Write` for files >50 lines

**Schema files — the append-only conflict is resolved (#5799).** Schemas now live in
per-domain modules (`schemas_agent.py`, `schemas_analytics.py`, `schemas_terminal.py`,
`schemas_workflows.py`, `schemas_code.py`, `schemas_system.py`, and siblings), so parallel
`response_model=` batches targeting *different* domain files no longer collide and may run
concurrently.

Two batches appending to the **same** domain module still conflict — that is a git limitation
with concurrent appends, not a code conflict. Per the same-file rule in [`CLAUDE_REVIEW.md`](CLAUDE_REVIEW.md#pr-granularity) they may overlap; reconcile deterministically:

```bash
# Step 1: take origin/main as the authoritative base
git show origin/main:autobot-backend/api/<schema-module>.py > autobot-backend/api/<schema-module>.py

# Step 2: append the new schema classes from our branch at the end
# (extract them from git diff or the conflicting branch's version)
```

---

## Agent Delegation

**Split by output type, not by convenience.**

- **Deliverables — implement directly.** Code, fixes, reviews, acceptance criteria: do them in
  the main session. Round-tripping a deliverable through a subagent adds a translation layer
  and loses the context that makes it correct.
- **Mechanical work — delegate to a Haiku agent.** Sweeps, inventories, per-PR status checks,
  log triage, caller traces, "which of these N files does X". Mechanical means deterministic,
  verifiable from its output, and requiring no judgement that ships.

**Delegation is not free** — a subagent costs a spawn, a prompt and its own context. For a
single deterministic command, run it inline. Delegate mechanical work only when it is also
**high-volume** (output would flood this context), **repeated** (N independent checks that can
fan out in parallel), or **high-discard** (most of what is read is thrown away).

**Tiers — pick by output type, not task difficulty.** This is the in-repo copy; the extended
routing table and the never-hand-to-Haiku list live in the global model-tiers doc. The tiers are
named by alias; the pinned ID for each alias is written only in
[`autobot_shared/ssot_claude_models.py`](../../autobot_shared/ssot_claude_models.py) (`CLAUDE_TIER_MODELS`).

| Tier | Model | Use for |
|---|---|---|
| Haiku | `haiku` | mechanical work — sweeps, status checks, inventories, capture |
| Fable | `fable` | plans and design documents — PRDs, architecture proposals |
| Sonnet | `sonnet` | deliverables — code, reviews, acceptance criteria, approvals |

Never hand Haiku a deliverable or a judgement that ships. Each agent declares its own tier in
its plugin definition (`autobot-dev-skills` agents); an agent with no `model:` inherits the caller's model, which
is a bug rather than a default.

**Verify what comes back.** A subagent's report is an assertion, not evidence — more so the
cheaper the model. Confirm the artifacts (`git log`, `gh pr list`, read the file) before
acting on it. No artifacts ⇒ the work did not happen; resume it yourself.

**Worktree Isolation Warning:**
Do NOT use `isolation: "worktree"` for agents that create PRs. Instead, create manual worktrees:
```bash
git worktree add .worktrees/issue-XXXX -b <branch> origin/main
cd .worktrees/issue-XXXX && git branch --unset-upstream
```

**Worktree Path Enforcement:**
- ALL file operations must target the worktree's absolute path
- Pass absolute path to sub-agents explicitly
- No nested worktrees — all flat under `.worktrees/`

**If subagent fails:** Switch to direct implementation immediately.

**Subagent Bash Permission Constraint:**
Subagents cannot autonomously acquire Bash permission. Run batch file-manipulation and git work in the main session.

**Available Agents** (plugin `autobot-dev-skills`, invoked as `autobot-dev-skills:<role>`; each role loads its lens through `/autobot-dev-skills:engineering <lens>` or `/autobot-dev-skills:review <lens>`):
- `senior-developer` — backend, frontend, database, devops, testing, performance, ai-ml, multimodal, refactoring
- `reviewer` — `/autobot-dev-skills:review code-reviewer` (MANDATORY on every PR), `/autobot-dev-skills:review code-skeptic`, `/autobot-dev-skills:review security-auditor`
- `planner` — `/autobot-dev-skills:engineering systems-architect`, `/autobot-dev-skills:engineering project-manager`, `/autobot-dev-skills:engineering project-task-planner`, `/autobot-dev-skills:engineering prd-writer`, `/autobot-dev-skills:engineering frontend-designer`
- `researcher` — `/research-hub to-issues`, `/research-hub technical`, adopt hand-off
- `writer` — `/autobot-dev-skills:engineering documentation-engineer`, `/autobot-dev-skills:engineering content-writer`
- `sweeper` — `/autobot-dev-skills:engineering repo-sweeper`, `/autobot-dev-skills:engineering conversation-compacter` (read-only)
- `memory` — `/autobot-dev-skills:engineering memory-monitor`, `/autobot-dev-skills:engineering memory-curator`

---

## GitHub Workflow

**Issue Labels — always apply:**
- **Type:** `bug`, `enhancement`, `tech-debt`, `refactoring`, `security`, `performance`, `testing`, `docs`
- **Area:** `backend`, `frontend`, `devops`, `database`, `mcp`, `rag`, `deployment`
- **Priority:** `priority: critical`, `priority: high`, `priority: medium`, `priority: low`
  — these four are the **complete** set; the repo defines no other `priority:` label, so a
  fifth value is a typo that silently applies nothing, not a new tier. `gh label list`
  is the check (#16447).

**Commit format:** `<type>(scope): <description> (#issue-number)`

**PR cadence — batch the scope, never block on CI.**

A CI suite costs the same ~10-20 min on the self-hosted runner whether the PR carries one
issue or five, so the default unit of delivery is a *batch*, and a running suite is never
a reason to stop working.

- **Group before branching.** Same files/module/layer, same kind of change, same risk →
  one worktree, one branch, one PR, one `Refs #N` line per issue in the body (`Refs #A, #B` links
  only #A), one commit per issue.
- **Every batched issue is fully delivered or dropped from the PR.** Partial delivery
  closes nothing; an unfinished issue leaves the batch, it does not leave the checklist.
- **Split when** the changes are independent, touch unrelated modules, carry different
  risk (a migration beside a copy fix), when one is likely to go red and would hold the
  rest hostage, or when the diff is past what one review pass can honestly cover.
- **On push, sweep the others once** — approval gate, CI verdict, behind-ness across every
  other open PR (`gh pr list --state open`) — merge/close what is ready, then pick the next
  issue. Overlap on a file is not a reason to defer: same-file rule in [`CLAUDE_REVIEW.md`](CLAUDE_REVIEW.md#pr-granularity).
- **Never busy-poll.** The PR just pushed is not re-read until the next push-time sweep.
  Its checks finish while the next batch is being built.

**Update the issue as work progresses — not only at closure.** Post the pickup (what is being
attempted, and the base SHA), any decision taken under a `Decision` heading, and the state you
stopped in if the session dies. The issue is the only record that survives a lost worktree or
a different machine.

**Link issues with `Refs #N`, never `Closes/Fixes/Resolves`** ([OWNER_RULES.md](OWNER_RULES.md) row 35): closing is a separate step after each AC is ticked with code evidence from origin/main; verify with `gh issue view`.

**CI diagnosis** and **posting comments correctly**: see [`CLAUDE_REVIEW.md`](CLAUDE_REVIEW.md)
— it owns both. In short: queued checks on the self-hosted runner are not failures, and a
comment body is literal markdown, never raw JSON or a file path.

**GitHub CLI Workarounds:**

- **`gh pr edit --body` and `--body-file` silently fail** when the repo has classic Projects attached. The body stays unchanged, and the exit code can be 0 (#14493), so it proves nothing. The only sign is this output:

  ```text
  GraphQL: Projects (classic) is being deprecated in favor of the new Projects experience
  ```

  Affected flags: `--body`, `--body-file`, `--base`, `--title`, `--assignee`, `--label`, `--milestone`, `--reviewer`.
  Use the REST API instead — it succeeds even with classic Projects attached:

  ```bash
  # Single-line body
  gh api repos/mrveiss/AutoBot-AI/pulls/$PR_NUMBER -X PATCH -f body="new body here"

  # Multi-line body (HEREDOC — required for PR descriptions with newlines)
  gh api repos/mrveiss/AutoBot-AI/pulls/$PR_NUMBER -X PATCH -f body="$(cat <<'EOF'
  ## Thinking Path
  why

  ## What Changed
  - change one
  - change two

  ## Verification
  evidence

  ## Model Used
  model id
  EOF
  )"

  # Body from a file
  gh api repos/mrveiss/AutoBot-AI/pulls/$PR_NUMBER -X PATCH -F body=@body.md

  # Update title
  gh api repos/mrveiss/AutoBot-AI/pulls/$PR_NUMBER -X PATCH -f title="new title"
  ```

  After writing, read the body back and look for a text you put in; do not trust the exit code.
  A convenience wrapper is available at `scripts/gh-pr-update-body.sh`. It reads the body back itself and fails
  when it is not the one that was sent:

  ```bash
  scripts/gh-pr-update-body.sh $PR_NUMBER "new body text"
  # or pipe a file:
  scripts/gh-pr-update-body.sh $PR_NUMBER "$(cat body.md)"
  ```

---

## Debugging, Errors, Self-Improvement

**Debugging:** Form a hypothesis first, then 3-4 commands to confirm/reject.

**Error Handling:** Auto-retry transient errors up to 2 times.

**Self-Improvement:** After corrections, update `tasks/lessons.md`.

**Elegance Gate:** For non-trivial changes, pause and ask "Is there a more elegant way?" — but elegance means the simplest correct solution.

---

## Pre-Merge Validation

Run these gates before creating a PR or merging any branch. Gates are ordered by cost — cheapest first.

*Local runs of these checks are superseded by [`OWNER_RULES.md`](OWNER_RULES.md) row 32 (2026-11-27): CI runs them. The commands below are reference for what the checks do (what CI checks), not a per-push step.*

```bash
scripts/pr-preflight.sh --issue N [--body pr.md] [--message msg.txt]
scripts/pr-preflight.sh --issue N --full   # also run the checks a path filter would otherwise skip
scripts/pr-preflight.sh --issue N --only 'ERE'   # run only the required checks whose name matches; the rest are named as not selected
```

The two `verify-precommit-config` checks run `pre-commit` themselves and check what it printed. The sweep half
(hooks executed, and any finding) needs the work committed, because its fixer hooks rewrite files; with
uncommitted changes, or no `pre-commit`, it is reported as not run.

**Before merging, run the other half — `scripts/pr-merge-gate.sh` (#15995).**

```bash
scripts/pr-merge-gate.sh                  # the open PR for the current branch
scripts/pr-merge-gate.sh --pr N           # or a specific one
```

It runs `scripts/pr_required_gate.py`, which reads the required-context list **from branch
protection**, unions check-runs with legacy commit statuses, takes the latest run per name, and
reports `never-reported` separately from `not-green`. A histogram of check states cannot tell a
green PR from one where CI never started — a context that never ran contributes to no bucket, so
`pending=0 fail=0` is produced by both. The verdict also names the preconditions it does **not**
examine (review threads, base freshness, branch conflicts, app pinning); exit 0 means
`CONTEXTS-GREEN`, never "mergeable".

It is a **separate command from the preflight, not a flag on it**: the preflight asks whether CI
would pass on the commit you are about to push, and this asks whether the head already on the PR
is clear to merge. Run before a push, its verdict would be correct, complete, and about the
commit the push is replacing — and `never-reported`, which it blocks on deliberately, is the
normal state seconds after a push.

It reuses the *same* logic CI does rather than approximating it: the same `awk` extraction as `pr-template-check.yml` (so a heading that is present but placeholder-only fails locally exactly as it does in CI), the same keyword regex as `pr-issue-validation.yml`, and black/isort/flake8/bandit with the same flags as `_gate-code-quality.yml` — including bandit's absent severity floor, which is stricter than the medium-and-up filter used elsewhere. It also catches backticks in a commit message (the shell executes them when the message is passed via `-m`), authorship trailers, conflict markers, and fleet IPs.

It also runs (or explains why it did not) each of the required status checks branch protection gates `main` on (11 contexts, read with `gh api repos/{owner}/{repo}/branches/main/protection --jq '.required_status_checks.contexts'`; the `Main` ruleset itself holds only deletion and non-fast-forward rules). Every check is path-filtered by default, using the same `.github/filters/*.yml` set its own workflow uses, so a diff outside those paths gets the identical "nothing to check" verdict locally that it would in CI. `--full` bypasses that filter and forces every check to actually run, and is also what turns on `api-wiring` (it builds the whole backend app to dump its OpenAPI schema, so it stays behind `--full` even on a relevant diff). Two checks are out of reach either way: `migration-matrix` needs a live PostgreSQL (set `AUTOBOT_MIGRATION_TEST_ADMIN_URL` to enable it), and `smoke-test` needs a Docker daemon plus three image builds and a running compose stack — reported SKIPPED with that reason rather than approximated (#15933). The gates below remain the reference; this runs the mechanical ones early.

**Match CI's interpreter first (#13573).** CI runs Python **3.14**. A box's default `python3` is often older, and every local gate silently uses it:

```bash
scripts/setup-ci-parity-env.sh           # build if missing, reconcile if stale; no sudo
scripts/setup-ci-parity-env.sh --check   # report only, never installs; exit 1 if stale
```

This builds the same environment `.github/actions/setup-python-suite/action.yml` builds — same interpreter, same `requirements-ci.txt` + `requirements-ci-test.txt`, same PyTorch CPU index, same venv path. `pr-preflight.sh` then picks it up automatically and reports which interpreter it used.

Running the gates on an older interpreter is not merely a version difference. **`black` skips its AST safety check** — the pass that verifies a reformat did not change the code — for any file using syntax newer than the running interpreter. It warns and passes anyway, so the weaker check is the silent one. Version-dependent tests are also unreproducible: `\z` in a regex is a `re.error` on 3.10 and valid from 3.12, so a red CI test can be green locally and diagnosable only from shard logs.

**The packages matter as much as the interpreter (#15091).** Local verification *is* expected to
match the declared dependency set — `setup-ci-parity-env.sh` is how, and it installs nothing outside
its own venv. Where it cannot be met, the mismatch is **reported, never gated**: a box below floor
stays usable for ordinary work, and a gate that blocked every local run on it would simply be removed.

Two places now say so, using the same reporter
(`pipeline-scripts/check_dependency_floors.py`, which reads the `-r` closure of `requirements-ci.txt`,
`requirements-ci-test.txt` and the two backend requirement files):

- `pr-preflight.sh` prints it in its `interpreter` section.
- every `pytest` run prints it directly beneath the pass/fail counts, so a bare `pytest` that never
  touches preflight still says it.

**The venv reconciles on every run, and refreshing is prompted, not automatic (#15130).** It used
to stop as soon as the directory existed, so it drifted: measured against the two files it installs,
21 of 86 declared versions were unsatisfied and **9 declared packages were not installed at all**.
The second number is the one that costs you a diagnosis — a test module that `importorskip`s a
missing package is never collected, so the run passes by doing less. Both are gone after one
reconcile; a reconciled venv reports **0 of 86**, absence included.

Which way each caller goes, and why:

| Caller | Behaviour on a stale venv |
|---|---|
| `setup-ci-parity-env.sh` | repairs in place — re-runs the same two `pip install -r` commands, then re-checks. Every shortfall seen has been an installed version *older* than a satisfiable declaration, which the reinstall fixes; `rm -rf` would re-download the whole torch stack to reach the same place. `--recreate` stays for what that cannot fix. |
| `setup-ci-parity-env.sh --check` | reports and exits 1. Installs nothing. |
| `pr-preflight.sh` | calls `--check` and **says so instead of claiming parity**. It does not install and does not fail the run — reinstalling under someone mid-review would be slow and surprising, and #15091's "reported, never gated" applies here too. |

The check is scoped with `--roots` to the two files the script installs. Judged against the backend
requirement files as well it would look permanently short, because those describe components neither
it nor CI's python suite ever installs — a number nobody can act on is noise. It also passes
`--require-present`, which is the one place absence counts as a shortfall rather than a neutral fact.

If your box is below floor and you cannot build the parity venv, **push and read CI** — a green local
run is not evidence for anything version-dependent. The concrete precedent: under the declared
fastapi 0.141.1, `APIRouter.include_router()` **defers**, appending an `_IncludedRouter` wrapper with
`path=None` instead of copying routes onto the parent; on fastapi 0.135.2 it copies eagerly. Measured
three ways (#15130): 0.141.1 with starlette 1.3.1 defers, 0.141.1 with starlette 1.6.0 defers, 0.135.2
with starlette 1.6.0 does not. **The deferral is fastapi's, not starlette's** — a starlette floor will
not reproduce or suppress it, so do not reach for one. A guard enumerating a router's routes therefore read 26 locally and 3 in CI
(#14998), and an `hasattr`-guarded walk finds nothing at all rather than raising. #15093 records the
behaviour and the sweep that bounds its blast radius; do not re-derive it.

### Gate 0: Duplicate Detection

Before running any other validation, check whether the branch contains commits whose patch is already in `main` (a solo squash-merged PR collapses N commits into one; merge-commit trains keep SHAs, so this mostly catches re-applied work). The SHAs can differ even though the diff is identical. `git log --cherry-pick` detects this by comparing patch IDs rather than SHAs.

```bash
# Gate 0: Duplicate Detection
DUPES=$(git log --cherry-pick --right-only origin/main...$BRANCH --oneline 2>/dev/null | wc -l)
TOTAL=$(git log origin/main...$BRANCH --oneline 2>/dev/null | wc -l)
NEW=$((TOTAL - DUPES))
if [ "$DUPES" -gt 0 ]; then
  echo "WARNING: $DUPES of $TOTAL commit(s) already in main — $NEW truly new"
  git log --cherry-pick --right-only origin/main...$BRANCH --format="  %H %s"
fi
```

**If DUPES == TOTAL:** The entire branch is already in `main`. Close the issue without creating a PR — the work is done.

**If DUPES > 0 but < TOTAL:** Some commits are new. Rebase the branch onto `origin/main` to drop the duplicate patches before opening a PR. This prevents merge conflicts and duplicate hunks in the diff.

**If DUPES == 0:** No duplicates — proceed to Gate 1.

### Gate 1: Syntax and Imports

```bash
# Backend
python -m py_compile <changed_files>
python -c 'import <module>' for each modified file

# Frontend
npx tsc --noEmit -p autobot-frontend/tsconfig.app.json
```

### Gate 2: Call-Site Impact

For every function removed or renamed, grep all callers and verify none are broken:

```bash
grep -r "old_function_name" --include="*.py" autobot-backend/ autobot_shared/
grep -r "oldFunctionName" --include="*.ts" --include="*.vue" autobot-frontend/src/
```

### Gate 3: Tests

CI runs the tests for the head; there is no local run ([OWNER_RULES.md](OWNER_RULES.md) row 32):

```bash
# superseded by OWNER_RULES.md row 32 (2026-11-27): no local test runs; CI is the gate
```

### Gate 4: Linting

```bash
# Use the project wrapper — it pins target-version=py312 + line-length=120
# so a host running Python 3.10 doesn't produce spurious diffs (#7249).
make format-check
# Or, equivalently, for the whole tree (note: `bash` prefix because
# scripts/*.sh files in this repo are committed without the exec bit):
bash scripts/format.sh --check
# For a specific file:
bash scripts/format.sh path/to/file.py
npm run lint --prefix autobot-frontend 2>&1 | grep "error"
```

Direct invocations like `python -m black <file>` from a Python<3.12 host
will silently downgrade to py3.10 syntax (Black emits a warning, not an
error) and produce 100+-line spurious diffs — always use the wrapper.
