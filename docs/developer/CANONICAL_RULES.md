# Canonical Rules Catalog

> **Tracking:** sub-umbrella [#7458](https://github.com/mrveiss/AutoBot-AI/issues/7458) of [#5060](https://github.com/mrveiss/AutoBot-AI/issues/5060)
> **Spec:** [`docs/superpowers/specs/2026-05-10-canonical-check-workflow-design.md`](../superpowers/specs/2026-05-10-canonical-check-workflow-design.md)

This file lists every canonical-pattern rule enforced by `tools/lint/canonical_check*.py` and `autobot-frontend/scripts/canonical_check.mjs`. Each rule has a stable `RULE_ID`, a tracking GitHub issue, and a severity. **BLOCK** rules fail pre-commit; **WARN** rules emit a notice; **AUDIT** rules appear only in the periodic audit report.

## How rules are organized

```
tools/lint/canonical/rules/        Python AST rules (run by canonical_check.py)
tools/lint/canonical/infra_rules/  Shell / YAML / Dockerfile rules (run by canonical_check_infra.py)
autobot-frontend/scripts/canonical/rules/  Vue / TS / JS rules (run by canonical_check.mjs)
```

Each rule module exports: `RULE_ID`, `ISSUE`, `SEVERITY`, `TARGETS`, `DESCRIPTION`, `FIX_HINT`, and a `check()` function.

## Wave 0 — foundation rules

| Rule ID | Issue | Layer | Severity | Description |
|---|---|---|---|---|
| `py-print-smoke` | #7458 | Python | warn | Pipeline smoke test — bare `print()` in production code |
| `sh-echo-debug-smoke` | #7458 | Infra | warn | Pipeline smoke test — `echo "DEBUG: ..."` in shell |
| `fe-console-log-smoke` | #7458 | Frontend | warn | Pipeline smoke test — `console.log()` in production code |
| `fe-secrets-one-home` | #21909 | Frontend | block | A file outside the Secrets page (`/secrets`, or the SLM's own secrets page) calls the secrets list, create, update or delete API |

## Wave 1 — canonical-debt enforcement rules (#10577)

Added in PR for issue #10577 (umbrella #10569). All rules are Python AST rules run by `canonical_check.py`.

| Rule ID | Issue | Layer | Severity | Description | Repo-wide count (2026-06-28) |
|---|---|---|---|---|---|
| `py-adhoc-db-engine` | #10570 | Python | block | `create_engine`/`sessionmaker` outside the canonical async factory | 0 (promoted to BLOCK in #10627: 4 prod waived as sync-over-canonical, 1 script waived, 34 test sites waived) |
| `py-hardcoded-url` | #10573 | Python | block | `http://localhost\|127.0.0.1:PORT` literal — resolve via `ssot_config` | 0 (promoted to BLOCK after #10627 cleaned all 87 sites: 5 prod fixed, 6 prod waived, 76 test waived) |
| `py-banned-suffix-filename` | #10575 | Python | block | Source file named `_fix`/`_v2`/`_old`/`_copy` — edit canonical module | 0 (clean after sibling PRs; BLOCK safe) |
| `py-sync-requests-in-async` | #10576 | Python | block | Blocking `requests.*` inside `async def` — use async HTTP client | 0 (promoted to BLOCK after #10627 cohort 1 cleared all 14 sites) |
| `py-duplicate-concept` | #10577 | Python | block | `Enhanced*`/`Unified*` class shadows a base-name class in the same file | 0 (promoted to BLOCK in #10666: all 5 sites renamed/consolidated) |
| `py-client-disconnect-one-home` | #20939 | Python | block | An `except` for `WebSocketDisconnect`/`ClientDisconnect`/connection reset that skips `autobot_shared.client_disconnect` | 0 |

## Frontend lookup rule (#24005)

| Rule ID | Issue | Layer | Severity | Description | Repo-wide count (2026-12-28) |
|---|---|---|---|---|---|
| `fe-table-lookup-fallback` | #24005 | Frontend | block | `table[key] ?? fallback` or `\|\|` on a plain table: for a key such as `constructor` it finds what every object inherits. Use `ownValue(table, key, fallback)` from `@autobot/ui` | 0 |

It is a text rule: it knows a table by its declaration in the same file, or by an UPPER_CASE name that the file does not declare as a list (a literal with nothing called on it). Left to review:

- a table reached through a chain the file does not declare (`store.statuses[id]`), or kept in a class field or an object;
- a table typed by the name of a type (`const m: NameMap = x`, `ref<NameMap>(x)`), or returned by a function (`labels = labelMap(t)`);
- a literal looked up in place (`{...}[key] ?? x`), and a member of the entry (`table[key]?.length ?? 0`);
- a fallback in another statement: `if (table[key])`, `table[key] ? a : b`. Use `ownValue(table, key, null)` there too;
- filling a table by keys from outside (`if (!groups[key]) groups[key] = []`): start it as `Object.create(null)`.

**Severity rationale:**

- `py-banned-suffix-filename` → **block**: repo-wide scan on 2026-06-28 found 0 violations after sibling PR #10575 cleaned all `_fix`-named scripts. Safe to fail-fast on new introductions.
- `py-adhoc-db-engine` → **block**: all 39 violations resolved in #10627 py-adhoc-db-engine cohort (2026-06-29): 4 prod services waived as sync-sessionmaker over canonical engine (background thread context), 1 standalone admin script waived, 34 test-local in-memory engine/session sites waived. Safe to fail-fast on new introductions.
- `py-sync-requests-in-async` → **block**: all 14 violations cleared by PR for #10627 cohort 1 (2026-06-28). Four files converted to `aiohttp.ClientSession`. Safe to fail-fast on new introductions.
- `py-hardcoded-url` → **block**: all 87 violations resolved by #10627 (2026-06-29): 5 prod sites fixed via `config.llm.ollama_endpoint` / `config.slm_url`, 6 prod sites waived (bootstrap fallbacks + embedded templates + instructional log text), 76 test sites waived (fixture URLs, mock data, test-only port values). Safe to fail-fast on new introductions.
- `py-duplicate-concept` → **block**: all 5 violations resolved in #10666 (2026-06-30): enhanced_memory.py renamed to task_memory.py, unified_processor renamed to processor, Phase9PerformanceMonitor renamed to HardwarePerformanceMonitor, Phase9MonitoringSystemTest renamed to HardwareMonitoringSystemTest, Phase9MonitoringManager renamed to HardwareMonitoringManager. Safe to fail-fast on new introductions. Exception: `FlashAttentionV2` / `TestFlashAttentionV2` registered in ARCHITECTURE_EXCEPTIONS.md.
- All others → **warn**: pre-existing violations exist across the codebase. Each rule's tracking issue owns the migration. Promote to BLOCK once the issue is closed and a follow-up repo-wide scan is clean.

## Waivers

Inline waiver:

```python
print("hi")  # canonical: ignore py-print-smoke — bootstrap script (#7458)
```

File-level waiver (top of file):

```python
# canonical: file-ignore py-pep604 — generated by openapi-codegen
```

A waiver without a `#NNNN` issue reference is itself a violation. Globally disabling a rule is not supported via waivers — edit the rule's registry instead, which appears in PR diffs and code review.

## Adding a new rule

1. Create `tools/lint/canonical/rules/py_<name>.py` (or appropriate package) exporting the rule contract.
2. Add positive / negative / waiver fixtures under `repo_tests/lint/canonical/fixtures/<rule>/`.
3. Add `repo_tests/lint/canonical/rules/test_<rule>.py` with at least 4 assertions (positive, negative, waiver, metadata).
4. Add a row to the table above.
5. File or reference a tracking issue under [#7458](https://github.com/mrveiss/AutoBot-AI/issues/7458).
