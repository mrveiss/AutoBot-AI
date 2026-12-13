# AutoBot Core Rules (Detail Reference)

> This file contains the full text of the 6 core rules. CLAUDE.md summarizes them;
> agents and sessions should read this file only when they need the complete policy.

---

## Rule 1: Check Before Writing

**Before writing a single line of code or documentation:**

- Search for existing implementations: `grep`/`glob` or `git log --oneline --grep="<topic>"`
- Check existing docs: `ls docs/`, `gh issue list`, recent commits
- Review related files in the same module/directory
- Search session memory for prior decisions — the file-based store lives in the agent's own memory directory, outside this repo
- Only after confirming nothing exists should you write new code or docs

**Before implementing anything, verify:**
1. Is the issue still open? `gh issue view <number>`
2. Are there any existing PRs or branches? `gh pr list | grep <issue>`
3. Any recent commits? `git log --oneline -20 --grep="<keywords>"`
4. Is there already code that partially implements this? Quick grep/glob search

If you find existing work, USE IT — don't reimplement from scratch.

> Violation: Writing a utility that already exists in `autobot_shared/`, or starting implementation without checking for an existing PR.

---

## Rule 2: Reuse Existing Code

**Always prefer existing code over new code:**

- Import and call existing utilities, helpers, and services
- Extend existing classes/functions rather than duplicating logic
- Use `autobot_shared/` utilities before writing custom implementations
- If similar code exists elsewhere, refactor to share it — never copy-paste

**Redis Client — always use canonical utility:**

```python
from autobot_shared.redis_client import get_redis_client
redis_client = get_redis_client(async_client=False, database="main")
# NEVER: redis.Redis(host="<database-ip>", ...)
```

Databases: `main`, `knowledge`, `prompts`, `analytics`

**Hardcoding Prevention — always use SSOT config:**

```python
from autobot_shared.ssot_config import config
redis_host = config.redis.host
```

```typescript
import { getBackendUrl } from '@/config/ssot-config'
```

Pre-commit hook enforces this. Guide: [`HARDCODING_PREVENTION.md`](HARDCODING_PREVENTION.md)

**Network Configuration — never hardcode IPs:**

Always check existing config files for correct network ranges. Use environment variables or SSOT config.

> Violation: Writing a new Redis helper when `autobot_shared.redis_client.get_redis_client` already exists, or hardcoding `<database-ip>`.

---

## Rule 3: Standardize for Reuse

**Write code that others can reuse:**

- Place shared logic in `autobot_shared/` or the appropriate shared module
- Match existing naming, signatures, and patterns in the codebase
- Generalize implementations when the cost is low (no over-engineering)

**Function Length:**

| Lines | Action |
|-------|--------|
| ≤30 | Ideal |
| 31–50 | Consider refactoring |
| 51–65 | Must refactor before merge |
| >65 | Immediate refactoring required |

Use **Extract Method** pattern: create `_helper_function()` with docstring referencing parent issue.

**File Naming — FORBIDDEN suffixes:** `_fix`, `_v2`, `_optimized`, `_new`, `_temp`, `_backup`, `_old`, date suffixes.

**Code Ownership:** `mrveiss` is the SOLE OWNER and AUTHOR of ALL AutoBot code.

```python
# AutoBot - AI-Powered Automation Platform
# Copyright (c) 2025 mrveiss
# Author: mrveiss
```

**UTF-8 Encoding:** Always use `encoding='utf-8'` explicitly.

**Cache TTL Overrides — never hard-code Redis TTLs (#6743):**

Hard-coded Redis TTLs are bugs. For any surface where operators may need to tune
memory pressure, declare a module-level constant resolved from an env var with a
logged-fallback default.

Known tunable TTL and work-budget env vars:

| Env var | Default | Controls | Code location |
|---------|---------|----------|---------------|
| `AUTOBOT_CHAT_SESSION_CACHE_TTL` | `86400` (24 h) | TTL (seconds) for `chat:session:*` Redis keys | `autobot-backend/chat_history/cache.py` — `_resolve_chat_session_cache_ttl()` |
| `AUTOBOT_CALL_GRAPH_SCAN_BUDGET_SECONDS` | `30` | Seconds the call-graph AST scan may run before it stops and reports the scope it covered. Half the tightest `/api/` `proxy_read_timeout` the repo ships (60s container/user-template, 300s bare-metal), because a scan that outlives the gateway 504s the browser while the backend keeps working (#17651) | `autobot-backend/api/codebase_analytics/endpoints/call_graph.py` — `CALL_GRAPH_SCAN_BUDGET_SECONDS` |

Canonical resolver pattern (copy for every new tunable TTL surface):

```python
# module-level constant — resolved once at import time
_CHAT_SESSION_CACHE_TTL = _resolve_chat_session_cache_ttl()

def _resolve_chat_session_cache_ttl() -> int:
    """Return TTL seconds for chat:session:* Redis keys."""
    raw = config.chat_session_cache_ttl  # reads AUTOBOT_CHAT_SESSION_CACHE_TTL
    if raw is None:
        return TTL_24_HOURS  # from constants/ttl_constants.py
    try:
        value = int(raw)
    except ValueError:
        logger.warning(
            "AUTOBOT_CHAT_SESSION_CACHE_TTL=%r is not an integer; falling back to %ds (24h)",
            raw, TTL_24_HOURS,
        )
        return TTL_24_HOURS
    if value <= 0:
        logger.warning(
            "AUTOBOT_CHAT_SESSION_CACHE_TTL=%d must be positive; falling back to %ds (24h)",
            value, TTL_24_HOURS,
        )
        return TTL_24_HOURS
    return value
```

Rules:
- Env var name: `AUTOBOT_<AREA>_<RESOURCE>_TTL` (screaming-snake, `AUTOBOT_` prefix)
- Always log a warning with the invalid value and the fallback when env var is absent or invalid
- Constant must be positive; reject zero or negative with warning + fallback to default
- Never call `int(os.getenv(...))` inline at call sites — use a named `_resolve_*` function

> Violation: Hard-coding `expire(key, 3600)` or reading the env var inline at call sites.

**Logging:**

```python
# Backend — the canonical logger
from autobot_shared.logging_manager import get_logger
logger = get_logger(__name__)
logger.info("Message: %s", data)
```

```typescript
// Frontend
import { createLogger } from '@/utils/debugUtils'
const logger = createLogger('ComponentName')
```

No `console.*` or `print()` — pre-commit blocks these.

Backend code uses `get_logger`. A config-mocking test harness is not a reason for a bare
`logging.getLogger(__name__)`: `get_logger` validates every config value it reads and falls
back to its defaults (#19288). One narrow exception: root `pytest_plugins` modules
(see `ARCHITECTURE_EXCEPTIONS.md`, "Root pytest plugins — stdlib logging").

> Violation: Hardcoding a value that belongs in SSOT config, or writing a private helper that duplicates a public one.

---

## Rule 4: Clarify Requirements Before Starting

**This rule is scoped to *ambiguous* work.** When the issue is clear, implement — a brief plan
then code, per `CLAUDE_WORKFLOW.md` "General Workflow". Clarification is the gate for genuine
ambiguity, not a preamble to every task.

**When requirements are incomplete:**

- Read the full issue/PRD and identify every gap, ambiguity, or missing edge case
- Ask all clarifying questions UP FRONT in a single pass — not mid-implementation
- Do not start until you can describe the complete expected end result in concrete terms
- In an autonomous `/loop`, asking means **posting** the question with a recommendation and
  continuing — never blocking the tick

**Simplicity First — always prefer the simplest approach:**

- When the user asks to remove/fix something, do NOT add extra validation or defensive code unless requested
- If the scope is unclear, ASK rather than assuming a more complex approach
- Solve the stated problem — don't over-engineer for hypothetical edge cases

**Architecture Confirmation — before implementing any ambiguous task, state:**
1. **Approach:** What method/pattern you'll use
2. **Assumptions:** What you're assuming about architecture, startup, deployment
3. **Scope:** What will change and what will stay the same

Wait for user confirmation before writing code.

**Architecture exceptions:** When deviating from a standard pattern intentionally, document it in [`docs/developer/ARCHITECTURE_EXCEPTIONS.md`](ARCHITECTURE_EXCEPTIONS.md) with rationale and a grep check.

**No Temporary Fixes (ZERO TOLERANCE):**
- No quick fixes, workarounds, or disabling functionality
- No hardcoding to bypass issues, try/catch hiding errors
- No "TODO: fix later" comments
- Identify root problem → fix underlying issue → verify → remove workarounds

> Violation: Starting implementation from a vague issue, or creating a "partition mode" when the existing mode just needs extension.

---

## Rule 5: Verify Before Reporting Complete

**Before claiming any work is done, show evidence it works:**

- Run the relevant test, lint check, curl, or build command and include the output
- Never say "done", "fixed", or "complete" without proof
- If the change touches multiple layers (backend + frontend, multiple nodes), verify each one

**Issue is complete ONLY when:**

1. All code committed with issue refs
2. All acceptance criteria verified
3. Tests passing
4. Code reviewed
5. Closing summary added to issue
6. Issue status = closed
7. Worktree removed (if one was created)
8. Feature branch deleted (local + remote)

**Pre-commit & Linting:**

- Maximum line length: 120 characters (enforced by flake8/ruff)
- After ANY commit attempt, verify changes were actually committed
- Never mix unrelated staged files — stage and commit in focused batches
- Bulk operations: commit in batches of 10–15 files max
- **NEVER** use `git commit --no-verify`
- **NEVER** pass `-c core.hooksPath=…` to a git command either — it is the same rule wearing
  different clothes (#15961). Inside a worktree `.git` is a *file*, so a relative value resolves
  to nothing: git finds no hooks, runs none, and the commit succeeds looking **exactly** like one
  where every hook passed. It is the more dangerous of the two, because the flag reads as
  configuration hygiene and the resulting commit carries no trace, where the other at least names
  itself. Git already shares hooks with every worktree through `$GIT_COMMON_DIR/hooks`, so the
  override can only ever remove them — delete it rather than correcting its value. Guarded by
  `repo_tests/hooks_path_override_15961_test.py`.

**Bulk File Changes:**

- Apply changes in batches of **10–20 files at a time**
- Test on **2–3 representative files first** before bulk operations across 50+ files
- If a bulk fix script produces syntax errors: stop, fix the script, re-test

**Pre-commit Stash Bypass (Issue #2512, #1503):**

The pre-commit wrapper (`scripts/hooks/pre-commit-branch-guard-wrapper`) runs `pre-commit run --files <staged>` instead of calling the framework hook directly, eliminating stash push/pop issues.

**Deployment Verification Checklist — after deploying to ANY remote server:**

1. No .env override conflicts
2. Correct Python interpreter (Python 3.14 deadsnakes PPA venv)
3. Database migrations current
4. Service actually restarted
5. Endpoints responding
6. No errors in recent logs

> Violation: Saying "the bug is fixed" after editing a file without running the code.

---

## Rule 6: Report Every Discovered Problem

**"It was already there" is never a reason to ignore a problem.**

Every bug, inconsistency, security issue, hardcoded value, or tech debt found must be reported **AND, by default, FIXED**. "It was already there" is never a reason to leave it. File a tracking issue for visibility, then fix it — in the **same PR when it's in-scope**, or a **fast-follow PR** when larger. Do not merely file-and-move-on.

**Classification:**

Fix along the way WITHOUT asking (file a tracking issue, then fix — same PR when in-scope):
- Any pre-existing bug in a file/module you are already modifying
- A pre-existing defect that nullifies or undermines the change you're making (e.g. a missing `await` that makes the code you just optimized a silent no-op; a mangled list entry that disables a security check)
- Security vulnerability, data-corruption risk, syntax/import error, swallowed exception, or other correctness bug
- Low-risk correctness fixes with a clear root cause — always add a regression test

Create issue + ASK before fixing:
- Large refactors, architecture/product decisions, or feature builds (PRD-gated) — surface with a recommendation, don't build unilaterally
- Fixes with a wide/risky blast radius or genuinely ambiguous intended behavior

Create issue + DEFER (don't ask):
- Genuinely unrelated bugs far from the current change
- Speculative optimizations with no measured impact (e.g. bounded analyzer loops)

**Filing is never blocked.** Not by a rate limit, not by queue depth, not by any governor. A
finding you cannot file is a finding lost. Ratios inform what you *work on*; they never stop
you recording a problem.

**When an issue is complete, start the next one.** Push the PR and pick up the next
non-colliding issue rather than waiting on CI — see the never-idle order in the global
instructions.

> Violation: Noticing a broken error handler and not creating a GitHub issue because "it's not my task."

---

## Never Escalate Privileges (#13090)

**Never `sudo`, and never run any application service as root.** If a task appears to need
root (e.g. dumping a schema that requires starting a backend), that need is itself a finding
to report under Rule 6 — not an obstacle to route around. #12662: an agent escalated to root
to get an OpenAPI schema dump, produced a *worse* result than the unprivileged run that had
already succeeded, and left 147 root-owned files the repo owner had to remove by hand —
root-owned files cannot be cleaned up without root, so the cost always lands on someone else.

A guard belongs in `.claude/hooks/block-dangerous-commands.sh` (denying a bare `sudo`
invocation outright) so this rule doesn't decay the way an unenforced comment does — proposed
in #13090, not yet landed: hook scripts reject edits from the same tool access used for
everything else in this repo, so applying it needs someone with a different access path.
Until it lands, this rule is process-only — read it, don't rely on being stopped.

- **Service secrets belong in a tmpdir, never a worktree.** A service that auto-generates key
  material when its env vars are unset (e.g. the SLM backend's `.slm_keys`) must be given
  explicit throwaway values in a temp location first — a scratch worktree is not a safe home
  for generated secrets.
- **Leave no root-owned files.** Any file you create must be removable by the repo owner
  without `sudo`. If you ever find one, that is the signal something upstream already went
  wrong — report it under Rule 6, don't just delete it and move on.

> Violation: Starting a backend as root because an unprivileged attempt printed a warning, without checking whether the warning was actually fatal.

---

## Rule 7: Behavioral Grep for Extraction PRs (#5372)

**Extraction PRs (pulling a duplicated pattern into a shared composable/utility + migrating N sites) MUST grep for the *behavior*, not just the *symbol*, and document before/after hit counts in the PR description.**

**Why:** The issue body enumerates sites by symbol name at filing time. Symbol names drift (rename, different convention per consumer); behavior does not. Symbol-only greps underreport consistently — **~50% of extraction PRs in one session shipped incomplete migrations** and required follow-up PRs.

**Required PR section:**

```markdown
## Behavioral grep audit

Before:
\`\`\`bash
$ grep -rnE "<behavior regex>" <tree>
# N hits
\`\`\`

After:
\`\`\`bash
$ <same grep>
# 0 hits (or explicit follow-up with #N filed)
\`\`\`
```

**Rule of thumb:** Match the pattern body (e.g. `key === 'Tab'` and `shiftKey &&` for focus-trap code), cast wider than the issue's enumeration, and run **twice** — once loose, once tight — to catch the delta.

Full Phase 0d specification and concrete examples: `/autobot-dev-skills:lifecycle batch-implement`, Phase 0d.

> Violation: Filing a follow-up issue #5410 for 2 dialogs that the original #5371 grep should have surfaced, because #5371 grepped for `handleKeydown` (symbol) instead of `key === 'Tab'` (behavior).

---

## Rule 8: Outbound HTTP Goes Through the Guarded Fetch (#13625)

**Every outbound connector/integration HTTP request MUST declare an egress policy. Never build a bare `aiohttp.ClientSession`, and never call the shared client without `guard_egress`, against a host that came from stored config or user input.**

Two mechanisms, and which one you need depends on redirects:

| You need | Use |
|---|---|
| A request that must NOT follow redirects | `get_http_client().tracked_request(..., guard_egress=...)` |
| A request that MUST follow redirects | `ssrf_guard.pinned_request_with_redirects` |

`guard_egress` validates the URL and then **refuses redirects** — it raises if you pass `allow_redirects=True`. That is deliberate: validating a URL and then letting aiohttp follow a 302 elsewhere is worse than no guard, because it reads as protected. `pinned_request_with_redirects` is the one that re-resolves and re-pins *every hop*.

**Why:** This rule previously existed only as a docstring inside `ssrf_guard.py`. Six connectors — Confluence, Jira, GitLab, Gitea, Nextcloud and the `integrations/base.py` session builder — were written against bare `aiohttp` with a host string-concatenated from stored config, and a grep for `is_public_url|ssrf_guard|pinned_connector` across all six returned **zero hits**. A rule nobody can find is a rule nobody follows.

**The private-network opt-in:**

A self-hosted Confluence/GitLab/Nextcloud instance legitimately lives on an RFC-1918 address, so a public-only guard would break the feature it protects. `AUTOBOT_CONNECTOR_PRIVATE_NETWORK_EGRESS` (default **off**) permits that range — and *only* that range:

| Target | Flag off | Flag on |
|---|---|---|
| Public address | allowed | allowed |
| RFC-1918 / IPv6 ULA | blocked | **allowed** |
| Loopback | blocked | blocked |
| Link-local, incl. `169.254.169.254` cloud metadata | blocked | blocked |
| Multicast, reserved, unspecified | blocked | blocked |

**Two constraints that are not negotiable:**

1. The opt-in applies to the **operator-configured instance host only**. User-supplied content and download URLs are validated public-only, unconditionally — a connector that fetches an attachment from a URL inside a document must not inherit the instance host's exemption.
2. Config-store-time validation is still the goal (**#13625 item 3, not yet built**). Today the check is per-request, which costs a DNS lookup per call and does not close the rebind race between the check and the connect — `pinned_connector` is what closes that, and it does not yet thread the private-network opt-in. Do not read this rule as claiming the race is handled.

**When adding a connector:** if you are typing `aiohttp.ClientSession(` and the URL contains a value read from config, stop. And if you are calling `tracked_request` without `guard_egress`, that is the same mistake with fewer characters.

**What enforces this rule, and what does not (#17576).** `knowledge/connectors/egress_policy_test.py` enumerates the connectors directory and fails any `tracked_request` call whose arguments carry no `guard_egress`, per call rather than per file, plus any bare `aiohttp.ClientSession` outside the one exception the #12992 ceiling records. It carries two floors so a glob matching nothing fails instead of passing.

Its population is that **one directory**. Repo-wide, about fifty non-test modules call `tracked_request` and nothing classifies the rest — whether each needs a policy is open (#17576 AC4, blocked on a decision about service-to-service calls whose host comes from SSOT). So outside `knowledge/connectors/`, this rule is a rule and not a gate: breaking it there costs nothing automatic. Four connectors sat unguarded for as long as the guard's population was a hand-written list of five filenames.

**`urljoin` does not pin a host.** `urljoin(base, path)` returns `https://evil.example.com/x` for a path of `//evil.example.com/x`, and the caller's credentials go with it. If a path segment can come from stored data or a server response, assert the result still starts with the base.

---

## Latency Budgets

**Hot paths have explicit p95 targets. PRs touching these paths must include a perf measurement or justify any regression.**

| Hot path | p95 target |
|---|---|
| Memory wake-up (L0+L1 injection) | ≤ 100 ms |
| KB hybrid search (no rerank) | ≤ 200 ms |
| KB hybrid search (with rerank) | ≤ 500 ms |
| Memory-graph entity lookup | ≤ 50 ms |
| Agent-tool dispatch overhead | ≤ 30 ms |
| Pre-compact hook (background) | ≤ 500 ms |
| Stop hook (background) | ≤ 500 ms |
| Chat turn p95 (agent response start) | ≤ 1500 ms |

**PR template line for hot-path changes:**

```
Perf impact on [memory wake-up / KB search / entity lookup / tool dispatch / hooks / chat turn]: [measurement or N/A]
```

**Enforcement:** Any PR that degrades a hot path beyond its p95 target must include either a Prometheus histogram measurement confirming the regression is within budget, or an explicit justification approved by the reviewer.

**Prometheus histogram verification** — ensuring each target above has a corresponding histogram — is tracked as a separate follow-up. Do not block PRs on missing histograms; file a discovery issue if a histogram is absent.

> Violation: Merging a change to KB hybrid search without reporting measured p95 latency when the code path is on the hot-path list above.

---

## Decorator Order Fix Tool

`tools/lint/check_decorator_order.py` enforces the `@router.*` / `@with_error_handling` decorator order (see #6558, #6633, #6638).

**Check-only (default, used by pre-commit):**

```bash
python3 tools/lint/check_decorator_order.py <file-or-dir> ...
```

**Auto-fix mode (opt-in):**

```bash
pip install libcst   # one-time
python3 tools/lint/check_decorator_order.py --fix <file-or-dir> ...
```

`--fix` uses libcst to correct violations in place while preserving formatting, comments, and docstrings.
It fixes both patterns in a single pass:

- **Pattern A** — `@with_error_handling` above `@router.*`: swapped so `@router.*` is outermost.
- **Pattern B** — two adjacent `@with_error_handling` decorators: outer duplicate removed.

The pre-commit hook entry in `.pre-commit-config.yaml` does **not** include `--fix` — CI always runs check-only so it never silently mutates files.  `--fix` is a developer convenience for bulk remediation.

`libcst` is a soft dependency: if not installed, `--fix` prints an error and exits 1.

---

## AUTOBOT_* Environment Variables

All `AUTOBOT_*` environment variables must be registered before use, and the
pre-commit hook `env-vars-documented` enforces this.

The generated reference table, along with how to add a variable, is in
[`ENV_VARS.md`](ENV_VARS.md). It has its own file so that env-var PRs don't
conflict here (#16317).
