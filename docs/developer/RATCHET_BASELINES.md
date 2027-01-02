# Ratchet Baselines

> **Tracking:** [#15897](https://github.com/mrveiss/AutoBot-AI/issues/15897)

A ratchet freezes a baseline that its own detector produced. At the moment of
freezing, that baseline cannot distinguish **"the tree contains N instances"**
from **"the detector can see N instances"** — and nothing in the pattern ever
forces the difference to surface.

Four baselines were re-derived by implementations sharing neither enumeration nor
matching with their detectors; the fifth (hardcoded-values) was inspected rather
than re-derived and is congruent **by construction**, which tests nothing about
detector blindness — it is listed below as outstanding, not as evidence. **Four had a boundary a reader cannot see. The one
that passes is the one that declares and guards it.**

## What goes wrong

Whatever the detector is blind to becomes permanently exempt **without appearing
in the baseline** — the list whose entire purpose is to record exemptions. An
exemption you can read is a decision. An exemption caused by a blind spot is
invisible, and the ratchet reports clean forever.

There are two independent directions, and only one of them is checkable with the
detector alone. That is why only one of them ever gets built:

| Direction | Question | Checkable by the detector? |
|---|---|---|
| **Staleness** | Does every baseline entry still match something? | Yes — hence `--audit-baseline`, and #15896's `test_the_baseline_still_describes_real_citations` |
| **Blindness** | Does the detector's population equal the tree's? | **No, by definition** — a census performed by the instrument inherits the instrument's blind spot |

## How to read the numbers on this page

Every count below is labelled with its scope and predicate, because this page's
own subject is numbers that do not carry the frame they depend on — and an
earlier draft presented these without one.

All figures are measured against **`origin/main`** on the date of the
commit that introduced them, over the **whole of git history on that branch**
(12,786 commits) unless stated otherwise.

| Cluster | Predicate | Population |
|---|---|---|
| 2,426 · 7,087 · 7,373 · 5,033 | `no-commit-trailers.yml:79-95`, applied as the workflow applies it — `grep -iE`, owner and bot identity exemptions | commits on `main` |
| 497 · 501 · 499 · 5,574 · 5,244 · 47 | `check_python_file_size.py`'s walk, `EXCLUDED_PREFIXES` applied, `MAX_LINES = 600` | tracked `.py` files |
| 8 · 26 · 35 · 246 · 464 | #15896's citation filter versus its `tokenize.STRING` re-derivation | `repo_tests/*.py` |

Two clusters are deliberately **not** comparable across rows: `8 vs 26` is one
filter against another over the same files, while `497 vs 497` is a baseline
against a tree. A number is only evidence alongside the question it answered.

## The rules

### 1. State the boundary where a reader meets the baseline

Every guard is scoped, and a narrow scope is not the defect. **An undeclared
scope is.** A file type never opened is indistinguishable, in the baseline, from
one opened and found clean.

Write the boundary into the baseline file or the detector's docstring, in the
place someone lands when they read the number.

### 2. A test must fail when the boundary moves

A stated boundary that drifts silently is a stale comment. `check_python_file_size.py`
declares `EXCLUDED_PREFIXES` **and** pins it with
`test_excluded_prefixes_mirror_the_pre_commit_config`, which fails if the audit's
scope and the hook's `exclude:` diverge. That pairing is what makes the exclusion
a decision rather than an accident.

`duplication-guard.yml`'s SLM scope once carried the same shape (#16401), an
exclusion for the Ansible mirror of `slm/agent/`. The mirror is gone (#18548: the
`slm_agent` role deploys `autobot-slm-backend/slm/agent/` itself), the exclusion
with it, and `ansible/tests/slm_agent_deploys_source_tree_18548_test.py` fails if
a copy is ever tracked under `roles/` again.

### 3. Derive the population a second way before freezing it

Once, at freeze time, and again whenever the matcher changes — not a permanently
maintained second implementation. A change to *what the detector matches*
invalidates the cross-check; a change to formatting or messaging does not.

Do **not** build a shared harness for this. A generic harness reintroduces the
shared implementation this whole page is about. The second derivation has to be
ad hoc by construction; independence is the property doing the work.

### 4. Compare sets, not counts

Two implementations can agree on a total and disagree on membership. #15896's
cross-check compared the sets and found the symmetric difference empty — that is
the assertion worth making, not `26 = 26`.

### 5. The second implementation must replicate the *predicate*, exemptions included

This is the rule most likely to catch whoever follows this page, because it was
found by hitting it.

A re-derivation of the commit-trailer gate first reported **3,444** and **8,010**
violations. Both were wrong: the log had been flattened with `tr -d '\n'` before
matching, destroying the `^[[:space:]]*` anchoring the gate's regexes depend on,
and neither the owner nor the bot exemption had been applied. The numbers were
large, plausible, and nearly published.

**A re-derivation that drops the original's anchoring or exemptions is not
measuring the same predicate.** It answers a looser question and reports the
answer as though it were the same one.

The predicate is the pattern **and its invocation**, not the pattern alone. A
second re-derivation of this same gate read `coauthor_re='^[[:space:]]*Co-authored-by:'`
as case-sensitive and reported **2,426** against the correct 7,087. The `-i` is
on the `grep` seventy lines below the assignment
(`.github/workflows/no-commit-trailers.yml:165`), and the trailer's dominant
spelling in history is `Co-Authored-By:` — 7,373 against 5,033 — so dropping the
flag silently discards the majority case.

**2,426 is not obviously wrong**, and neither were the 3,444 and 8,010 above.
That is the whole difficulty: both re-derivations of this one gate produced
large, plausible numbers from a correctly transcribed regex, and nothing in
either result announced which predicate had actually been measured. The first
author's script escaped only because it **passed `re.I` explicitly**; Python
stores the flag on the compiled object but enforces nothing about a second
implementation, which is free to omit it and did. So the re-derivation must
reproduce the flag **and** the invocation, not merely the pattern text — parity
here was a choice that happened to be made, never a property of the language.

### 6. Give the re-derivation a known positive it must find

The instrument checking the instrument is an instrument, and it gets the same
free pass everything else on this page is about.

A re-derivation of the file-size ratchet first reported **497 over-limit files
with no baseline entry** — a catastrophic-looking finding produced by parsing
`KNOWN_LARGE` as an `ast.Assign` when it is annotated and therefore an
`ast.AnnAssign`. The parse returned zero entries, so every file read as missing.
A second attempt to count the same baseline by grep returned **501**, then
**499** on a variant — both catching docstring lines, and neither agreeing with
the AST parse's 497.

So assert a **known positive** before the output means anything: a case whose
answer you already have, which the detector must find.

    assert found_control, "detector does not find the known instance — result below is meaningless"

This is not a floor on the count. A floor on the count is a claim about the
*result*, so it breaks the moment a population is legitimately empty. Not every
ratchet starts empty — the file-size baseline on this page was introduced with
**497** entries — but one that does is exactly the case a count floor rejects,
and it rejects it for having nothing wrong with it. A known positive is a claim about the
*instrument*, so it holds at any population size including zero, and it is the
only one of the two that distinguishes **"nothing is wrong"** from **"nothing
was measured"**.

That distinction is the whole point: *a zero from a broken detector is
indistinguishable from a clean codebase.* A count that changes when you rephrase
the question — 497, 501, 499 — was never a count, and only a fixed known case
tells you which of the three instruments to trust.

**And this is the one rule on this page a lone author can apply.** Every other
error recorded here was caught by a second party or a second method, never by
the author rereading — which is a strong argument for independent re-derivation
and a weak one for individual care, because nobody can reread their way out of a
blind spot they share with their own instrument. A known positive is different:
it is a *technique*, available to one person, and it is what turns "apply the
check to the measurement" from a diagnosis into something you can actually do.


**The same rule applies to a mutation, from the other end.** A mutation that
*survives* is a claim to check, not a result to report. One re-derivation on
#15962 replaced a return statement and left the `subprocess.run(["git",
"ls-files", …])` above it, so the file still read as git-sourced: the mutant
survived, the detector was correct, and the probe was the broken thing. Re-run
against the whole block it failed 1 of 12.

A known positive proves the detector **can** fire. It does **not** prove that a
given probe did what it claimed — those are separate facts and only the pair
covers both directions. Verifying the mutation proves the probe **did** what it
claimed. Both exist because an instrument's output
cannot distinguish *"the subject is broken"* from *"I measured wrong"* — and a
surviving mutant is the more dangerous of the two, because it presents as a
finding rather than as a silence.

### 7. Pin the quantity the rule limits, not a ratio of it

A ratio moves when its denominator moves. duplication-guard pinned jscpd's
duplicated-lines **percentage** one hundredth above its measurement, and #16308
failed it by deleting about 4.5k lines of dead code. It kept the same 135
clones and the same 4,729 duplicated lines, but scanned 255,420 lines instead
of 259,937, and that reads as 1.85% against a 1.82% pin. The rule was "no new
duplication". The gate measured duplication per line of code, and deleting
unique code raises that. #16319 moved both scopes to the absolute
duplicated-line count.

The duplication-guard pins live in `.github/duplication-pins.json` (read by `.github/workflows/duplication-guard.yml` and lowered post-merge by `scripts/duplication_pin_lowering.py`).

Before freezing a ratio, ask whether a change the rule should welcome can move
it: deleting unrelated code, or splitting a file.

**A ratio is acceptable when its numerator and denominator are the same
population**, because then every welcome change moves both. That is the
discriminator, and it is the question above rather than an exception to it.

jscpd failed because the two were different populations: duplicated lines over
*all* scanned lines, so deleting unique code moved the denominator alone.
Contrast the reach floor in #17142, where `hooks-path-override` requires its
sweep to cover 0.98 of the tracked files carrying its own suffixes. Adding
`.md`, `.ts` or `.vue` files moves neither side; adding or splitting a `.py`
file moves both by one. The ratio is the right form there precisely because an
absolute floor was *not*: the constant was re-pinned seventeen times, and every
re-pin was correct when written — a constant does not rot, the tree grows past
it.

**The first version of that change got this wrong in exactly the way this rule
describes**, and this rule was already written when it did. It took a fraction
of the whole tracked tree as a floor on a counted subset, so a month heavy in
`.md` would have closed the floor on the population and tripped the guard with
nothing wrong. The fix was to reference the population the guard actually
bounds. So: ask the question for the ratio you are about to freeze, not for
ratios in general.

### 8. A migration assertion inherits the baseline it records

When a ratchet changes form — a constant becoming a ratio, a floor becoming a
fraction — the natural way to prove the new bound is no weaker is to record the
old one and assert the new one exceeds it. That assertion is only as good as the
figure it recorded.

#17142 recorded the tracked-file count as the denominator for a guard that
bounds a subset of it. Had the declaration been fixed and the recorded baseline
left alone, the test written to stop the claim drifting would have gone on
passing against the wrong denominator — **certifying the drift it existed to
prevent.** It fails in the one direction nobody re-checks, because a passing
migration test reads as "the migration was faithful".

So when you change the form of a bound, change the recorded baseline in the same
commit, and state which quantity the recorded number is of. A baseline whose
units are implicit is a baseline that cannot be checked.

## Worked example — the one that passes

`scripts/python_file_size_known_large.py`, measured against
`origin/main`:

| | |
|---|---|
| tracked `.py` | 5,574 |
| in the walk's declared scope | 5,244 |
| in scope and over `MAX_LINES` (600) | **497** |
| `KNOWN_LARGE` entries | **497** |
| over the limit with no entry | **0** |
| entries whose file is now compliant | **0** |

Exact congruence in both directions — the only one of the five satisfying
staleness *and* blindness.

It is not luck. The blindness was here, was severe, and was found:
`scripts/check_python_file_size.py:34-40` records that `audit_ceilings` used to
iterate `KNOWN_LARGE.items()`, so it *"could re-verify a file someone remembered
to list, never discover one nobody did"* — and a repo-wide walk then found **509
files already over the limit with no entry at all**. `reconciler.py` surfaced it
at over 2,000 lines, absent from the list entirely.

47 `.py` files over the limit still sit outside the walk. That is **not**
blindness, and the difference is the whole point: the exclusion is declared
(`EXCLUDED_PREFIXES`), justified (it mirrors the hook's own `exclude:`), and
guarded (a test fails if the two drift). A reader can discover the boundary by
reading it, and the boundary cannot move silently.

## Worked example — the shape of the failure

**#15896, citation guard: baseline 8, true population 26.**

The scan matched lines starting with `#`, or — for Python — lines *containing* a
triple quote. That matches the line opening or closing a docstring, never a line
*inside* one, and in this codebase the citations live in docstring bodies. Across
246 `repo_tests/*.py` there were 35 occurrences; the filter saw 4.

The PR's justification for its rule was *"it costs nothing, because the form is
already rare — 8 instances in 464 files."* **That 8 was produced by the same
filter**, so it counted what the filter could see. Freezing it would have made 18
citations permanently exempt with no record that they existed.

It was caught by deriving the population a second way — `git ls-tree` enumeration
instead of `Path.glob`, `tokenize.STRING` tokens instead of AST docstring spans —
and comparing the sets. Both implementations now agree at 26 with an empty
symmetric difference.

## Evidence across the five

| Ratchet | Boundary | Declared? | Guarded? | Baseline vs population |
|---|---|---|---|---|
| file-size | `EXCLUDED_PREFIXES` | yes | yes | **497 vs 497** |
| citations (#15896) | docstring bodies unreadable by the filter | no | no | 8 vs 26 |
| commit-trailer | history unexamined; only PR ranges | **yes** (#15897) | no | 4 vs 7,087 |
| `inline_generics` | counter matches inside comments (#15771) | no | no | 562 vs 558 (`autobot-frontend`), 87 vs 86 (`autobot-slm-frontend`) |
| hardcoded-values | `HV_SCAN_EXTENSIONS`; systemd units unreachable (#15903) | partly | no | **not independently re-derived** |

**`inline_generics` re-measured 2026-09-20 (#15897), superseding the 577/573 this
page originally cited.** The enforced baselines in
`repo_tests/frontend_api_contract_ratchet_test.py` had already moved to 562 and 87
by unrelated work between this issue's filing and this re-derivation — a reminder
that any number on this page decays the moment something else touches the file it
describes, which is the whole reason a re-derivation states its own date. The true,
comment-stripped population, independently re-counted (`git ls-files` enumeration,
a comment-aware character scan — not `Path.rglob` over raw text, which is what the
live detector uses) is 558 for `autobot-frontend` (4 JSDoc example lines, all
`* apiClient.get<...>` inside a `/** */` block) and 86 for `autobot-slm-frontend`
(1 JSDoc line). **The enforced constants stay at 562/87 — the detector's own
output — until #15771 fixes the comment-matching defect itself; that issue owns
the detector, not this page.** Lowering the enforced baseline to 558/86 without
also fixing the detector would fail the ratchet on its own very next run, since
`_measure()` calls the unfixed detector and would report 562/87 again immediately.

### Why commit-trailer is the clearest case

Its remedy is *nothing*. The gate is correct — `pull_request`, `rev-list
BASE..HEAD`, forward-only — and the alternative, rewriting 12,786 commits, is
worse than the problem. The 7,083 unbaselined violations are not outstanding
work.

The defect is entirely in what the number **4** communicates. Under a header
reading *"a RATCHET, not an allowlist… entries may only be REMOVED"*, a reader
takes four outstanding violations in a nearly-clean tree. It is four gate events.
The fix is one paragraph saying what the count is a count of — now in
`.github/commit-trailer-baseline.txt`'s own header, so a reader hits it at the
number, not only on this page. **Not guarded**: nothing pins that the paragraph
stays present, unlike file-size's `EXCLUDED_PREFIXES`. A comment can still drift
silently; only a test closes that gap, and none exists for this one yet.

That case separates **"the boundary is invisible"** from **"the code is wrong"**
more cleanly than any of the others, and it is why rule 1 is about disclosure
rather than coverage.

### hardcoded-values stays un-re-derived, stated rather than left ambiguous (#15897)

Deliberately out of scope for this pass, not merely unfinished. The other four
ratchets each match ONE thing — a line-size ceiling, a docstring citation shape, a
trailer regex, a call-site pattern — so a second implementation is one enumerator
and one matcher. `detect-hardcoded-values.sh` is a dozen independent detector
categories (IPs, ports, model names, URLs, filesystem paths, DSNs, timeouts, role
strings, and more, each in `scripts/lib/hardcoded-value-rules.sh`) feeding one
1,404-entry baseline. Re-deriving it to the same standard as the other four means
an independent second implementation *per category*, not one script — doing that
at the quality bar the worked example above sets is its own effort, not a spare
hour inside this PR. `--audit-baseline` (mentioned above) already checks
**staleness** — an entry claiming more findings than the current scan produces —
which is the checkable direction. It answers nothing about **blindness**, the
direction this whole page is about, which is why the summary table still marks
this row outstanding rather than checked off.

## The secrets baseline: scan, audit, strip (#16353)

`.secrets.baseline` is not one of the five ratchets above — entries are added as
well as removed — but it is a baseline the same way: frozen output a detector
produced, read by a hook and a CI gate that must agree with it. Since #16353 it
carries no `line_number`. A loaded entry's `line_number` defaults to 0
(`PotentialSecret.load_secret_from_dict`'s default, detect-secrets v1.5.0), the
pre-commit hook's `SecretsCollection.trim` only overwrites a **non-zero** stored
value, and `PotentialSecret.json` omits a zero field on write — so a stripped
baseline stays stripped through the hook, and a line-only move in an
already-findings file produces no diff.

**Adding a newly audited entry must follow this order, not any other:**

1. **Scan** — `detect-secrets scan --baseline .secrets.baseline`. This is a full
   fresh rescan (`baseline.create()` in `detect_secrets/main.py`) merged with
   the existing verdicts via `SecretsCollection.merge()`: the merge keeps the
   *fresh scan's* secrets — every one of them, old and new, now carrying a
   real, non-zero `line_number` from the live scan — and that same `merge()`
   copies over only `is_secret`/`is_verified` from the old baseline. This is
   the step the design comment on #16353 already established re-adds the
   field; `--slim` is ignored alongside `--baseline`.
2. **Audit** — `detect-secrets audit .secrets.baseline`, to label whatever the
   scan added. This step needs the line numbers step 1 just restored.
   `audit_baseline` (in `detect_secrets/audit/audit.py`) calls `secrets.trim()`
   with no `scanned_results` — on a baseline that already has an entry for
   every currently-existing file, this only drops entries whose file vanished,
   it does not touch `line_number` — then `_classify_secrets`, which iterates
   `get_secret_iterator(secrets)`. That iterator yields only entries with
   `is_secret is None` — the newly-scanned, unlabelled ones. For each,
   `_classify_secrets` calls the singular `get_raw_secret_from_file(secret)`
   to render the code snippet the auditor labels. That function raises
   `NoLineNumberError` when `not secret.line_number`, and the caller's
   `except NoLineNumberError` **breaks the whole classification loop** — one
   unlabelled entry with `line_number == 0` stops the audit at whatever entry
   the iterator reaches first, silently, with no further entries reviewed.
   Running `audit` before `scan`, or after stripping, hits exactly this on any
   baseline that still has something unlabelled.
3. **Strip** — `jq --indent 2 'del(.results[][].line_number)' .secrets.baseline
   > tmp && mv tmp .secrets.baseline`, then commit. Re-run this every time
   after step 1, since step 1 re-adds the field to every entry, not only the
   new ones.
   Then run `python3 pipeline-scripts/normalize_secrets_baseline.py` (#22758):
   detect-secrets stamps every rewrite with `generated_at`, so two PRs that each
   touch the baseline conflict on that one line even when their entries do not
   overlap. The script removes the stamp and keeps files and entries sorted (by
   hashed secret, then type), so a rewrite produces a minimal diff. The same
   script runs as the `normalize-secrets-baseline` pre-commit hook right after
   `detect-secrets`, and `repo_tests/secrets_baseline_is_normalized_22758_test.py`
   fails when the stamp is back or the entries are unsorted.

**Traced, not run — what happens if `audit` is run directly on the committed,
already-stripped baseline, with no prior scan.** Every entry in the committed
baseline already carries `is_secret: false`, so `get_secret_iterator` yields
nothing, `_classify_secrets` returns without ever calling
`get_raw_secret_from_file`, and the command is a harmless no-op: nothing to
classify, nothing to render, `NoLineNumberError` never raised. The failure mode
above is specific to an **unlabelled** entry with a zero line number — which is
exactly why the strip is the *last* step, applied only once nothing unlabelled
remains, and never a substitute for running audit first.

## A guard whose backlog can reach zero needs synthetic fixtures, not the live one (#15762)

A shrink-only baseline is meant to empty out. When it does, a test suite that
drove its assertions off the *live* baseline stops proving anything — and if
that suite also used the live baseline as its **input fixture**, finishing the
backlog breaks the tests, not just weakens them.

This happened for real: `pipeline-scripts/check_hook_exec_bits.py`'s
`_KNOWN_DORMANT` baseline (#14181) had two tests built against it —
`next(iter(guard._KNOWN_DORMANT))` and an assertion that it was non-empty. Both
held only while a real violation remained to classify. #15750 fixed the last
one, `_KNOWN_DORMANT` emptied, and both tests failed — **not because the guard
regressed, but because it succeeded.** A guard whose tests stop working when its
backlog reaches zero punishes finishing the work, and the cheapest way to make
CI green again would have been to reintroduce the violation.

**The fix, and the rule going forward:** every test for a shrink-only baseline
takes a synthetic instance of that baseline — `monkeypatch.setattr(guard,
"_KNOWN_DORMANT", frozenset({"a/planted/path"}))`, never `guard._KNOWN_DORMANT`
read live — paired with a synthetic mode/state map, never the repository's own
index. `pipeline-scripts/check_hook_exec_bits_test.py` now has this shape
throughout: `test_a_stale_fixed_dormant_entry_is_detected` and
`test_a_still_dormant_entry_is_not_flagged` prove the detector works using a
planted entry; the one test that reads the *live* baseline
(`test_no_known_dormant_entry_has_already_been_fixed`) asserts a property of
the current tree (nothing is stale right now) and is allowed to pass vacuously,
because the two synthetic tests beside it are what prove the check itself is
alive. That split — one live assertion, at least one synthetic proof the
assertion isn't vacuous — is the pattern to copy, not a special case for this
one guard.

**Checked against the other two named shrink-only baselines, not assumed
clean:** the file-size ratchet already has this — `test_an_entry_whose_file_is_
now_compliant_passes_and_is_left_to_the_bot` drives every `KNOWN_LARGE` entry
through the guard's own `verdict()` at `MAX_LINES`, using the hook's real function
against a synthetic size, not the live tree (since #22748 the entry passes and the
post-merge bot drops it; the guard's contrast is a size over the ceiling, which fails). `hardcoded_values_baseline.txt`
has it too, via a different mechanism: `detect-hardcoded-values.sh
--audit-baseline` is wired into `.github/workflows/ssot-coverage.yml` and fails
on a baseline entry that no longer matches anything in a fresh scan. Neither
needed new work here — this section exists so the next guard author checks
rather than assumes.

## Direct Redis constructors (#18553)

`repo_tests/redis_direct_constructor_18553_test.py` fails on a NEW direct Redis client
construction (`redis.Redis(`, `redis.asyncio.Redis(`, `StrictRedis(`, `from_url(`, a Redis
`ConnectionPool(`, `Sentinel(`, `RedisCluster(`, `from_pool(`) outside `autobot_shared/redis*`; `repo_tests/redis_direct_constructor_baseline_18553.py`
freezes today's sites with a verdict each (EXCEPTION + reason, or MIGRATE + slice).

- **Boundary:** tracked `.py` and `.sh` under the guard's `SCAN_ROOTS`, tests excluded. Not seen: a
  client a library builds from a URI (LangGraph checkpointer, Celery) and Python embedded in other
  file types. Declared in the guard docstring and the baseline header, pinned by the reach floor.
- **Matcher:** AST with the file's own `redis` imports resolved (so SQLite/Ollama pools do not match);
  shell scripts through `tools.lint._comment_syntax`. A comment or string mentioning a constructor is not a site.
- **Population derived a second way** (`git grep` over the same roots, sets compared): 32 files by grep, 28 by
  the AST; the 4-file difference is files that only MENTION `redis.Redis(` in a string or docstring.
- **Shrink:** counts are exact, so a removed site is stale until its entry is lowered; `FROZEN_TOTAL` may only
  go down.
- **One matcher, one baseline:** the matcher lives in `tools/lint/check_no_direct_redis.py`. This guard, the
  `no-direct-redis` pre-commit hook and the code-quality CI step all run it against the same baseline (the
  hook and the step on the changed files only). The earlier regex hook and its `# noqa: redis` opt-out are
  retired; a site is frozen here with a reason or it fails. The CI wrapper hands hooks `.py` (not `.sh`),
  so a shell-only change is caught at commit time and by this tree guard.

## Recorded exceptions to a shrink-only ratchet: the symbol-fork record (#18688)

A baseline that only shrinks cannot hold a fork that is correct: a separate service with its own
auth stack binds `get_current_user` on purpose, and listing it as debt means it never reaches zero.
`repo_tests/symbol_fork_exceptions.json` records those, so the baseline holds only real debt.

Each entry names `symbol`, `canonical` (the one site that needs no excuse), `sites` (every excepted
binding, exact `path:qualname`; a module-level binding's qualname is its name), `reason` and `issue`
(a full issue URL or `#N`). Rules, enforced by `tools/lint/check_symbol_forks.py` and
`repo_tests/symbol_fork_exceptions_18688_test.py`:

- A cluster whose every binding is the canonical site or a recorded site is not a fork. Any other
  binding keeps it, so a new third `get_current_user` still fails.
- An entry missing a field, or with an issue that is not a link, is rejected and exempts nothing.
- A recorded site that no longer exists is reported STALE. The record shrinks with the tree.
- `--freeze` writes the baseline from the clusters left after exceptions, so an excepted name
  leaves the baseline in a removals-only diff.

## Recorded exception: widening the UI-literal matcher to `label:` and `zeroText:` (#19885)

A matcher change that brings existing sites into a shrink-only baseline cannot pass the rule
"the baseline only shrinks". The owner decided on 2026-11-02 to freeze them **once** as a recorded
exception, rather than leave the fields unwatched.

- **Matcher:** `_SCRIPT_LITERAL` in `repo_tests/_ui_literal_scan.py` now includes `label:` and
  `zeroText:` beside `message:` and `title:`, under the same rule (capital then lowercase, at least
  five characters). Scope: `.vue` under both apps; `.ts` files are not scanned by this guard.
- **True count:** 120 literals in 24 `.vue` files, all `label:` (0 for `zeroText:`). Main GUI 46 in
  11 files; SLM console 74 in 13 files. The baseline grew by exactly those 120 digests and lost none.
- **Against the 187 lines in 32 files a plain regex gave:** that regex reproduces exactly (187 / 32),
  and it is the same population with the shape rule removed. 120 are detected; 66 are `label:` values
  under five characters or without a lowercase letter (`Info`, `PDF`, `Chat`, `AWS`), which the shared
  rule does not match for any key; 1 is a `label: '--'` in a template expression, not script. No hit was
  lost to the script-block restriction. The "about 24" in the issue was the file count (24 matches).
- **One-time:** this is a one-time freeze. It is not a precedent for freezing a later widening; the
  baseline shrinks from 120 as each literal moves to `t('...')`, and a NEW `label:` or `zeroText:`
  literal fails like any other (controls in `TestLabelAndZeroTextFields`).
- **Second derivation (rule 3):** the rough regex above, over the same files, compared as sets. The
  script kind is otherwise not independently re-derivable (no JavaScript parser in this suite).

**Second widening, no freeze (#19885 AC3, 2026-11-03).** The first widening still could not see
the three sites the issue names: `zeroText: '0B'`, `nullText: '0 B'` in a `.ts` formatter, and
`label: 'SLOs'`. The matcher now adds the key `nullText:` and two value shapes beside prose: a
byte size (`0 B`, `1.5 KB`) and an acronym plural (`SLOs`). The scan also reads the formatter
modules, `src/utils/format*.ts` in both apps, for the script kind. **True count: 0** new sites,
so the baseline did not change. Second derivation: `git ls-files` plus `grep -P` over 608 files,
which is a superset scope, since it reads whole files and not just `<script>`. It also found 0,
and a control string matched. A number with any other unit (`24h`, `3d`) is still not matched:
`3d` is a view-mode identifier in `KnowledgeGraph.vue`.

**Third widening, no freeze (#17688).** The scan removed every `{{ }}` before it looked for prose, so
`{{ pushing ? 'Pushing…' : 'Confirm' }}` held two English texts that neither guard saw. The kind
`interpolation` reads the literals an expression can evaluate to (`repo_tests/_ui_literal_interpolation.py`
lists the places). **True count: 58**, 51 in 23 main-GUI files and 7 in the SLM console. All were moved to
`t()` in the change that added the kind, so the baseline gained nothing, and the SLM console's zero now
covers interpolations too.

## Down-only tables are compared with the base, not with a hand total (#19283)

A per-entry table (file-size `KNOWN_LARGE` until #19673, the colour and palette baselines) used to carry a
hand-summed total or a mirrored copy, so that a raise showed up somewhere. Every PR that lowered
*any* entry then edited the same total line, and two such PRs always conflicted.
`repo_tests/_ratchet_base.py` now holds each entry to the same table at the base commit instead:
an entry above the base, or a key the base lacks, is a raise.

- **The base:** `AUTOBOT_RATCHET_BASE_SHA` in CI (a merge group's `base_sha`; on a push to
  main, the commit main pointed at before), else `HEAD^1`. Locally it is the merge-base with
  `origin/main`.
- **The backstop:** a PR run that spans a raise can be cancelled. Main's own push run then
  compares with `github.event.before`, always an ancestor, so the raise turns main red on the
  push that lands it. That holds only because every push to main runs: ci.yml keys a push's
  concurrency group on its commit, so a later merge cannot cancel it while it waits.
- **Fail closed:** a base that cannot be read raises `BaseUnavailable`. It never passes as
  "nothing rose".
- **Moving a table:** pass the old path after the new one,
  `base_table(root, ("new.py", "old.py"), NAME)`. Without it every entry reads as an addition.

## Size ratchets are gated against the merge base, not against their own table (#19673)

The three file-size gates (Python, shell, frontend) and the frontend API-contract ratchet used to
demand that a recorded number equal the file's current length, so every PR that shrank a
grandfathered file edited a shared sorted table, and PRs shrinking neighbouring entries conflicted.

**Rule:** for each grandfathered file F, `lines(F@HEAD) <= max(MAX_LINES, min(KNOWN_LARGE[F], lines(F@base)))`
(`_ratchet_base.growth_over_base`; a file at or under the limit is compliant, so a stale entry never
blocks it). The recorded ceiling is a down-only upper bound; the base blob
is the tight gate, so a shrink needs **no** table edit and the lines it cut cannot be spent back.
The frontend contract ratchet measures its five counts on the head and on the base tree and
requires `now <= base`; it keeps no recorded number at all.

- **The base** is whatever `_ratchet_base.base_commit` returns, and it measures the PR's own delta
  in both places:
  - *Locally:* `git merge-base HEAD origin/main` (override the ref with `AUTOBOT_RATCHET_BASE_REF`).
    Never the moving `origin/main` tip, so a file the branch did not touch reads equal to its base
    even after main has moved on.
  - *In CI* (`GITHUB_ACTIONS=true`): `AUTOBOT_RATCHET_BASE_SHA` when `ci.yml` sets it -- a merge
    group's `base_sha`, `github.event.before` on a push to main, or on a PR into `release` the merge
    base with main (#19466) -- else `HEAD^1`. For a pull request that is `HEAD^1` of the PR merge
    ref (`refs/pull/N/merge`), i.e. the base branch tip; the checkout uses `fetch-depth: 2` so it is
    readable.
  - *A dispatched run* (`workflow_dispatch`) with no `AUTOBOT_RATCHET_BASE_SHA` refuses (#20825): it
    tests a branch head, whose `HEAD^1` is the branch's previous commit, not its base. The one
    exception is a nightly of main (#23643, `AUTOBOT_NIGHTLY=true` on `refs/heads/main`), which tests
    main's tip, so `HEAD^1` is main before its last merge. Workflow code never spells `HEAD^1`
    (`repo_tests/pr_event_fields_are_gone_test.py`), so `base_commit` is the rule's one home.
  - *Why those agree:* the merge ref's tree is the base tip plus the PR's changes. A file the PR
    did not touch is identical at `HEAD` and at `HEAD^1` (main's newer content is in both), and a
    file it did touch differs by exactly the PR's edit. Locally `HEAD` is the unmerged branch, so
    the same file is identical at `HEAD` and at the fork point, and differs by the same edit. Both
    compare "this PR's edit" with "the file before it".
- **A file the base did not have is blocked:** a new file never earns an entry (an add still fails
  `test_no_entry_may_be_added`, a raised ceiling still fails `test_no_ceiling_may_exceed_its_baseline`).
  The message says `renamed? move its entry in the table` for a `git mv`.
- **Removed:** the "under its recorded ceiling, lower it" failure in `tools/lint/_file_size_guard.py`.
- **What the repo enforces about the table:** ceilings are down-only upper bounds; a ceiling above
  the measured size is harmless (the base gates the file), and so is an entry whose file has reached
  600 lines or fewer (#22748: the hook passes it). A PR that shrinks a grandfathered file, to the
  limit or past it, does not edit the table.
- **Shrinks are lowered by the bot, not by hand (#22748):** once a day (a stale ceiling is harmless),
  `.github/workflows/repin-size-ceilings.yml` runs `--repin-ceilings` of each gate (Python, frontend,
  shell) and opens ONE pull request that lowers every ceiling above its file's size and drops every
  entry whose file is at or under 600. While that PR is open the bot leaves its head alone (#22203: a
  replaced head voids the review) and records anything new in one marker comment; the first run after
  it lands opens the next. The mechanism is the gates' own `--repin-ceilings`, not a second rewriter.
  A raise is not a lowering, so it still fails `test_no_ceiling_may_exceed_its_baseline`.
- **A deleted or moved file needs no table edit either (#22759):** an entry whose path is absent from `git ls-files` is
  logged by `--audit-ceilings` (not failed), skipped by the base gate, and dropped by the bot; a moved file's new path
  is not grandfathered and still fails. A tracked file that cannot be read stays a finding and is never dropped, and
  `--repin-ceilings` drops nothing and exits 1 when the walk fails, is empty or is under the reach floor.
- **Manual use:** `python scripts/check_python_file_size.py --repin-ceilings` (likewise the shell
  and frontend checkers) is the same command the bot runs: it rewrites the integers of existing
  entries downward and deletes entries at or under 600; it reports an entry it cannot rewrite, and
  keeps line endings. An entry whose file was deleted or moved is informational only (#22759): the
  base gate skips it and the bot drops it on its next run.
- **Fail closed:** an unreadable base raises `BaseUnavailable`; it never reads as "nothing grew".

## One-time growth allowances for the size ratchets (#22391)

A grandfathered file may not grow (the section above). The one exception is a reasoned,
owner-approved allowance in `GROWTH_ALLOWANCE`, in `scripts/python_file_size_known_large.py` beside
`KNOWN_LARGE`: `path: (max_lines, base_at_approval, reason, approver)`. It exists for a change with no new logic,
such as one canonical import line that consolidates a second home into the SSOT.

- **Shape:** `path: (max_lines, base_at_approval, reason, approver)`. `max_lines` is an ABSOLUTE cap
  (`base_at_approval` plus the approved 1 or 2 lines), never a delta, so an entry cannot license growth
  twice: after the growth lands the base equals `max_lines` and a further line fails.
- **Effect:** the file's limit becomes `max(min(ceiling, lines(F@base)), max_lines)`
  (`_ratchet_base.growth_over_base(..., allowances=...)`), and the pre-commit and `--audit-ceilings`
  verdict reads `max(ceiling, max_lines)`. Only listed files are lifted; an unlisted file still fails on +1.
  `KNOWN_LARGE` ceilings are never raised, so `test_no_ceiling_may_exceed_its_baseline` is unaffected.
- **Approval:** an entry needs the owner's approval, named and dated in the entry. An agent never
  adds one on its own.
- **Removal:** an entry may be deleted only when `min(KNOWN_LARGE[F], lines(F@base)) >= cap` (growth is
  bounded by `min(ceiling, base)`, so a ceiling at the cap does not cover it while the base is below;
  `_ratchet_base.stale_allowances(allowances, ceilings, base_counts)` lists these) or when the file has
  been split below its ceiling. Pre-commit reads `max(ceiling, cap)`, so the ceiling must reach the cap
  too, and a ceiling is never raised. The check is advisory: failing on it would turn main red on every
  push after the growth lands.
- **Shrink then regrow:** a file that later shrinks may regrow up to `max_lines`, never past it; that
  is bounded at the approved +1 or +2 over `base_at_approval`.

## Local date and time formatters (#19905)

`repo_tests/frontend_local_date_formatter_ratchet_19905_test.py` pins the local declarations named
`formatDate`, `formatTime`, `formatDateTime`, `formatTimestamp`, `formatRelativeTime` and
`formatTimeAgo` under `components/`, `views/` and `composables/` of both frontends. It is modelled
on the byte/duration ratchet (#19680): one number in `PINS`, held down-only against the base by
`_ratchet_base.base_table`, and a reach floor from `repo_tests._reach.declare(...)` so a moved
folder cannot read as a clean 0.

- **Boundary:** a `function` or `const` bound to an arrow/function expression, or an object or
  class method/property, with one of those names. `const formatTime = createDateFormatter({...})`
  and `const formatDate = formatDateTime` are bindings of the kit's functions and are not counted.
- **What the pin holds:** i18n-aware relative-time formatters (the kit's English-only
  `formatTimeAgo` is gone, #19606; the name stays caught), formatters whose name says time but that format a duration (#19680, #19929), and declarations in files an
  open PR held when the ratchet landed. Lower `PINS` in the PR that moves one.
- **Inline and hand-assembled shapes (#19905):** the same guard also pins five shapes a declaration
  scan cannot see, each as its own `PINS` key over comment-stripped text: `inline_date_locale_calls`
  (`.toLocaleDateString(` / `.toLocaleTimeString(`), `inline_date_to_locale_string`
  (`new Date(x).toLocaleString(`), `intl_date_time_format_outside_kit` (`new Intl.DateTimeFormat(`),
  `hardcoded_locale_formatters` (a locale literal given to `createDateFormatter` /
  `createRecencyFormatter` or to a `toLocale*String` call; a live `locale: () => ...` is the
  accepted form) and `hand_assembled_date_fields` (`${d.getMonth()}`-style pieces). All are 0 except
  `hand_assembled_date_fields`, which is 1: GanttTimelineView's quarter tick ("Q3 2025") has no `Intl`
  form and is the one named exception. A number's `toLocaleString()` and
  `Intl.DateTimeFormat().resolvedOptions()` are not date formatting and are not counted. Only the
  first two keys count towards `scan()`; the rest are compared per key. Controls are in the test file.
- **Not independently re-derived.** Rule 3 asks for a second enumeration; this ratchet has only the
  detector's, so its count is as good as the regex. The fixtures in the test file are its positive
  and negative controls.
- **A branch doesn't repin (#19673):** the pre-push gate asks only when the branch changed a guard beyond its `floor=` lines. Merge trains still enforce every floor (`AUTOBOT_REACH_AUDIT=1`, train heads only) and repin the rest on their merged tree, so a branch hand-lowering a `floor=` is judged there, not locally.
- **Floors on main (#22110):** `ci.yml` also sets `AUTOBOT_REACH_AUDIT=1` for a push to main and a merge group, so the
  merge that drives a floor into its bottom band is the one that goes red; unrelated PRs only warn.
  `.github/workflows/repin-reach-floors.yml` runs the re-pin script on main and opens one PR (or updates the open
  one). A population floor must be a `declare()` to be covered: `reach_floor_migration_test.GRANDFATHERED` lists
  the bare ones not yet migrated.
  - The slack and floor-window checks fail only under `AUTOBOT_REACH_AUDIT` (trains, a push to main, a merge group); on an
    ordinary PR they only warn. A real loss below the floor fails everywhere.
  - Once a floor that can go stale (#23800, below) drifts into its band, later merge-group and train runs stay red
    until the re-pin PR lands.
  - An equality pin (`growth=0`, no skips) cannot be re-pinned mid-window by the script. The re-pin workflow's failing
    last step, with an `::error::` line naming the floor, is the signal that it needs a hand re-pin: set the pinned
    number to the live population and name in its comment the file that grew it (`env-alias-census` went 459 to 460
    when `ssot_ssh.py` added `AUTOBOT_SSH_PORT`, #22391).
  - **A floor named by a constant (#22806).** `declare(..., floor=NAME)` is the documented form when asserts reuse the
    number. The script resolves `NAME` to its single module-level integer assignment and edits that line: a re-pin
    rewrites the constant's value (its `# mid-window:` comment is refreshed as for a literal); an unpin removes the
    `floor=NAME` line, and the constant with its `#:` comment when nothing else reads it (another reference in the
    file, or another file that imports the module and names it, keeps it). Anything it cannot resolve to one integer
    (a name bound twice or to a computation, shared as the floor of several declarations, `module.NAME` from another
    module, a comprehension variable) prints `NOTE` and is left alone.
  - **What fails the job (#22806).** Only a `STALE <name>: <reason>` line, printed for each floor still stale after the
    re-pin. `SKIP` and `NOTE` lines are informational, so a green run's notes no longer read as errors.
- **Re-pinning the floor:** `python scripts/repin_reach_floors.py` after the tree grows or shrinks
  past the window.
- **A floor computed from the base (#19676):** a `declare()` without `floor=` gets
  `population at the base - skips - growth` (`repo_tests/_reach_base.py`), the bottom of the
  window a pin had to sit in. The base population is measured by the BASE's own declaration: the
  guard module as it was at the base commit, imported from a temp worktree of that commit in a
  separate `python -I` process. So a narrowed `discover` in the PR cannot pull the floor down with
  it. The base is the one `_ratchet_base.base_commit` resolves. A base that cannot be read or
  measured, a floor of zero or less, or a declaration the base does not have (a new guard) raises
  `BaseUnavailable`: a new guard pins `floor=` until it lands. Such a floor never goes stale and is
  never re-pinned. `PINNED_BY_DESIGN`
  lists the 16 guards that keep a `floor=`, each with its own reason: 8 are fixed-floor
  guards #19676 names (comment 6624200387) whose growth >= population at the base, so the computed floor
  is zero or less; the 9th, `browser-worker-one-manifest-21852`, is there because its computed floor is
  5 - 10 < 0. Six more (`import-cycle-edges`, `double-load-static-sources` and four CI-workflow guards)
  are the owner's 2026-12-14 decision to pin rather than compute, at max(current pin, mid-window) (#23154).
  The 16th, `env-fallback-read-sites-18094`, is explained under #23800 below.
  Three other guards that comment names (`chromadb-bind-launch-sites` 4-2,
  `chromadb-bind-host-override-candidates` 38-15, `dpkg-ansible-registrations` 6-3) do not meet that
  premise and use computed floors.
  `scripts/repin_reach_floors.py` UNPINs a
  literal floor the base can compute once the computed floor reaches the pin (it removes the `floor=` line; a
  computed floor below the pin keeps the pin, so no floor is lowered, #23582). A new
  guard pins `floor=` in its own PR until the base has it and its computed floor reaches the pin.
- **When a pin goes stale (#23800):** a pin the base can measure is a lower bound. `verify_floor` holds the sweep to
  the higher of the pin and the computed floor (`effective_floor`), and ordinary growth never makes that pin stale:
  the script leaves it until it can unpin it. Three kinds are still checked against their window: a guard the base
  cannot measure (new in the PR, or a computed floor of zero or less), one in `PINNED_BY_DESIGN`, and an equality
  pin (`growth=0`), where a new item is meant to be a deliberate edit. `env-fallback-read-sites-18094` is in
  `PINNED_BY_DESIGN` because `check_env_forks` enforces the same constant.
  A guard's own `examined()` and `completed()` calls read the bare pin, so that an ordinary guard run does not
  measure the base. `reach_declarations_test` applies the higher bound to the discovered population; `completed()`
  gets it only once the pin is removed. A hand-lowered pin is therefore not reported as stale: the sweep is still
  held to the base's floor, and the next re-pin run removes the pin.

## Path-filter entries are declared in place, not in a table (#21205)

`repo_tests/changes_job_equivalence_15360_test.py` used to carry `ALLOWED_ADDITIONS`, a pinned
count of the migration gate's entries and a SHA-256 of each filter file, so two PRs that each
widened a filter edited the same lines. The rules in `repo_tests/_filter_entries.py` replace them:

1. Every entry of the pre-#15360 snapshot (`fixtures/pre_15360_changes_jobs.json`, `content` only)
   is still in head, in order.
2. Every head entry the snapshot lacks cites `#NNNN` on its own line or in the comment block
   directly above its run of entries. A blank line ends the run. Write the citation when you add
   the entry; there is nothing else to edit.
3. No entry the merge base had is gone (`_ratchet_base.base_text`, fail-closed: `BaseUnavailable`
   is never a pass). A deliberate removal leaves `# retired #NNNN: '<entry>'` in the head file.
4. The migration gate's inline `migrations` entries are mirrored in its `on.push.paths`.

The line reader must agree with `yaml.safe_load` (aliases expanded). Controls and the planted
pair of non-conflicting PRs are in `repo_tests/filter_equivalence_base_21205_test.py`.

## Module-level import cycles (#17586)

`repo_tests/import_cycle_guard_17586_test.py` (engine: `repo_tests/_import_cycles.py`) fails on any non-trivial
strongly connected component of the module-level import graph that is not in its `BASELINE`.

- **Resolver.** No second resolver: every edge comes from `ComponentDependencyAnalyzer.extract_module_dependencies`
  (level-aware, #17583; with `known_modules` so `from pkg import sub` also yields `pkg.sub`), one statement at a time.
- **Population.** Every `git ls-files '*.py'` file under `autobot-backend`, `autobot-slm-backend`, `autobot_shared`,
  `tools`, `scripts`, `repo_tests` (8970 files on 2026-12-13; tests included, nothing vendored or excluded). Imports
  resolve against each runtime's roots (backend: repo root, `autobot-backend`, `autobot_shared`, the pytest extras;
  SLM: repo root, `autobot-slm-backend`, `autobot_shared`). The two backends share top-level names, so they are two
  graphs, never one namespace.
- **Counted.** Imports that run at import time (top level, `if`/`try`/`with`/class bodies). **Not counted:**
  function-local imports and `if TYPE_CHECKING:` imports. A facade cycle (`pkg/__init__` imports a child that does
  `from pkg import sub`) counts like any other.
- **Baseline.** Six facade cycles, 32 modules, each carrying `#23095`: `chat_workflow` (20), `code_intelligence` (3),
  SLM `api` (3), `redis_management`, `services/audit`, `initialization` (2 each). Keyed by the sorted member set; fails in
  both directions (new cycle, stale entry). Delete an entry when #23095 fixes it; never add one without an issue.
- **Reach.** Two declarations. `import-cycle-population`: at least 90% of tracked Python (`declare`, `min_fraction`,
  `roots=` the six trees). `import-cycle-edges`: module-level file edges, an absolute `floor=` plus `growth=`
  (`NOT_PATHS` in `_reach_policy_verdicts_mid`; measured 29502 across both graphs). A new guard pins `floor=` until it
  lands (#19676); drop the pin then.
- **Recorded, not asserted (2026-12-13).** Function-local and `TYPE_CHECKING` imports still close cycles that the
  module-level graph does not have: 919 distinct file-pair edges, spread over 1089 modules (one component of 920).
  These are the lazy-import workarounds; #23096 fixes the 15 that carry a "circular import" comment, and the figure is the place to look when asking whether the guard's scope should widen.

## Backend layer imports and raw environment reads (#22290)

`tools/lint/check_layer_boundaries.py` holds `repo_tests/layer_boundaries_baseline.txt`: one
`path, rule, count` row per file and rule. The matrix, the rules and what the detector cannot see are
in its docstring; the baseline's header points there.

- **Boundary:** non-test `.py` files under `autobot-backend/` and `autobot_shared/`. Calls to the
  typed readers in `env_utils.py` are allowed on purpose and are not counted.
- **Exact against the tree:** more findings than a row records fails, and so do fewer. A full sweep
  also refuses a layer prefix that matches no file, and a file count under `SCAN_FLOOR`.
- **Down-only against the base:** `repo_tests/layer_boundaries_ratchet_22290_test.py` fails a raised
  count or a new row (#19283). A moved or split file is a new row and is not grandfathered, as for the
  size ratchets (#22759). A base that has the checker or the baseline but not both at the listed paths
  fails, so a moved file cannot read as a first landing.
- **A new or renamed rule** is a widening: its rows are frozen once, as a recorded exception (#19885),
  by naming the rule and the owner's decision in that test's `FIRST_FREEZE`. A retired rule's rows at
  the base are ignored.
- **Second derivation (rule 3), at freeze time, 2026-12-25:** a separate throwaway script, with its own
  enumeration, matching and layer table, gave the same `(path, rule, count)` set as the baseline for all
  four rules (symmetric difference empty). A change to what the detector matches needs it again.

## Checklist for a new ratchet

- [ ] The population boundary is stated where a reader meets the baseline
- [ ] A test fails when that boundary moves
- [ ] The population was derived a second way before freezing, sharing neither enumeration nor matching
- [ ] That comparison was over **sets**, not counts
- [ ] The second derivation replicated the predicate — anchoring, exemptions, and all
- [ ] Both the detector and the re-derivation have a known positive they must find before their output is read
- [ ] The pinned quantity is the one the rule limits, so a change the rule should welcome cannot move it
- [ ] If the baseline can shrink to zero, its tests use a synthetic instance of it — never the live baseline as the test fixture

## Headroom of absolute declarations on the landing run (#17925)

A merge is a tree change nothing else gates, so an absolute reach declaration (a pinned `floor=` the base commit does
not take over from, such as a `growth=0` pin or one pinned by design; ceiling = `floor + skips + growth`) can sit exactly at its ceiling and the next merge pushes it over for everyone.
`repo_tests/ratchet_headroom_17925_test.py` measures every registered declaration on the tree that lands (the stack
tip) and writes the table to the job summary, tightest first, so `headroom 0` is visible before it is `-1`. Verdicts:
`ok` (under), `at-ceiling` (headroom 0, reported, still passing), `would-breach` (over, and the base was within the
ceiling, so this tree is the cause) and `already-breaching` (over, and the base was over too: reported, never blamed
on the stack). Where the reach audit is enforced (a stack tip, train head or merge group) `would-breach` fails the run
naming the declaration, the count and the ceiling. Declarations with no absolute ceiling (a `min_fraction`, a floor
computed from the base, or a pin that is only a lower limit, #23800) and any whose sweep could not run are listed under "Not evaluated" with the reason, never
counted clean. `repo_tests/_ratchet_headroom.py` holds the classification; the test drives a synthetic declaration one
under, exactly at and one over its ceiling and requires three different verdicts.
