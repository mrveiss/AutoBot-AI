# Measurement discipline — an empty result is not a true negative

> **Tracking:** [#15953](https://github.com/mrveiss/AutoBot-AI/issues/15953)

The same defect has been found here more than twenty times, by five sessions, in
one week. It is never the same code twice, which is why it keeps being filed as
new: **an instrument answers a narrower question than the one it is read as
answering, and the narrow answer is empty.**

Empty reads as *nothing is wrong*. It is also what *nothing was measured* looks
like.

## The law

> **If a query contains a selector — a field name, a path, a glob, an anchor, a
> marker, a prefix, a trigger condition — the sentence reporting its result must
> name that selector.**

A query that answers a narrower question does not fail. It succeeds, returns
nothing, and the nothing is indistinguishable from a true negative.

## Six families, six different remedies

Instances carry the issue they came from where one was filed. Some did not get
one — they were caught inside a single session's own work and fixed in the same
change, so there is nothing to link. **That absence is itself worth reading: an
instance with no issue number was found and fixed by the person who caused it,
which is the rarest outcome on this page and never the one to plan for.**


Sorting the instances showed these are not one law. Conflating them produces the
wrong fix.

### A. The query is narrower than its reading

| Instrument | Read as | Actually answered |
|---|---|---|
| `gh pr checks --json bucket` | is this PR green | required contexts only; `python-suite shard 8/8` is not one |
| branch protection's ten contexts | the tests must pass | `python-suite` and its eight shards are **not required at all** |
| `git log --oneline -3` per branch | how many bot pushes exist | the last three commits — the real count was 8, reported as 0 |
| `git merge-base --is-ancestor` | did this branch land | **NO for every squash merge**, by construction |
| check-runs on a merge commit | did this PR's checks pass | a squash creates a *new* commit that was never tested |
| `gh pr view --json headRefOid` | the head to test | a cached head that can lag the tip `gh pr merge` will land |
| a regex enumerating `ask\|allow\|deny` | find malformed decisions | only well-formed ones — an invalid value was unrepresentable |
| `systemctl show -p ActiveState` | is the unit healthy | `inactive` is also what a unit that does not exist returns |
| a guard matching `openssl req` anywhere in a role | does this role provision the shared keypair | it runs openssl — for a **different** keypair, in the same directory |

A tool refusing to answer looks identical to a tool answering "nothing".
`gh run view --log` writes *"the response contains terminal escape sequences"* to
**stderr** and nothing to stdout, so a piped read returns empty. Two sessions
independently read that as *the logs are gone* — one published "the logs are
expired", the other tried twice and reported it as an unresolvable gap.
`gh api .../logs --allow-escape-sequences` returns 212KB. **An empty stdout with
an unread stderr is not a measurement.**

**Remedy: name the selector where the result is reported.**

The last row is the sharpest: the instrument answered an **adjacent** question and
returned the good answer. The others saw less than claimed; that one saw
something else, and it looked identical.

### B. Evidence that is a name rather than a behaviour

Nothing is narrowed. Authored prose describing what code does is taken as proof
that it does it.

- An acceptance criterion ticked against `test_the_second_agent_learns_before_editing_not_at_merge`. Read in full, the body used intent `"x"` for the second edit, so nothing expressed *non-overlapping* — and `_, found = await acquire_aware(...)` discarded the half that proves the claim is granted (#15987). **An implementation that refused the claim passed it unchanged.**
- A criterion nearly ticked on `grep -cE "class Interest|branch|intent"` returning **66** — word frequency in a 300-line file (#15987).
- An acceptance list written from a two-hook symptom while a third hook carried the same defect.

**Remedy: read the behaviour, not the label.**

Worse than A, because a blind instrument is caught when someone re-measures. **A
ticked box and a closed issue are what stop anyone measuring again.**

B is the narrowest and most frequent instance of **F** below — a name is a
correct answer to *what is this called*, read as *what does it do*. It keeps its
own entry because its remedy is sharper than F's: for a test, read the body.

### C. A result produced and consumed by nothing

The check ran, was correct, and reached no decision.

- `unpushed: 6` printed, and the removal ran on the next line regardless.
- Two SHAs printed before a branch deletion, neither compared.
- `git push | tail` returning the pipe's exit status rather than git's.
- A sweep printing `MERGEABLE` beside `shards={'queued': 12}` **on the same line**.

**Remedy: after producing evidence, ask which line of the next action reads it.
If none does, delete the check or wire it in.**

### D. The instrument is right, and its correct output supports two causes

Not narrow at all — exactly as wide as it claims, and still misleading.

A gate reported, correctly, for hours: *"verdict would be about the wrong
commit"*. Read as **waiting for the object to catch up**. It meant **nothing is
coming, ever** — pushes had landed on branches but never registered as
`synchronize` events, so no workflow was ever dispatched. Three branch tips sat
with **zero** check-runs while Actions scheduled normally.

*Wait* and *force a `reopened` event or the work is never tested* are not close
to each other, and nothing in the output distinguished them.

**Remedy: of any true refusal, ask what else produces this output, and whether it
wants the same action.**

A verdict that stops you acting feels safe in a way one telling you to act does
not. A gate saying WAIT is indistinguishable from a healthy queue, so it receives
less scrutiny than one saying MERGE.

Worked example, from the gate's own author. A merge gate reported `STALE PR
OBJECT` — **truthfully, for an hour** — while the reviewer reading it supplied a
cause the gate had never reported. The output was correct and the explanation was
invented on top of it, and went unexamined because **a refusal feels like it has
already been investigated.** Nobody audits a "no".

That is also what separates D from the guard ladder's second rung. Rung 2 is a
*guard* answering an adjacent question; D is a *person* answering one on the
guard's behalf.

### F. The output is correct, complete, and about a different question

*(E is the sixth family and is introduced further down, with the gate ladder its
evidence belongs to. The letters are out of sequence because E was written first
and is cited by number on #16100 and #13148; renaming it would break those. The
sequence is stated here rather than left for a reader to trip over — on this page
above all, a label that does not match what it labels is the subject.)*

Nothing is narrowed and nothing is stale. The instrument answers perfectly — a
question next to the one being asked.

**The discriminator: would more data have changed the answer?** If yes, it is A —
the instrument saw a subset of the truth. If no, it is F, and no amount of
additional data will help, because the output was never about the thing.

- `js-yaml [high] 4.0.0 - 4.3.1` read as *no fix exists*, and an allowance written on it (#16089). That line is an exact answer to **which versions are vulnerable**. It answers **which versions exist** not at all — 4.3.1 is the last *affected* release, 4.3.2 was already shipping, and dependabot was already carrying the bump.
- `git cherry` reporting 5, 3 and 2 commits "not in base" for three worktrees whose work had landed. Accurate about patch-id divergence under squash merges; silent about landedness.
- `gh pr list --author @me` returning six sessions' PRs. Every branch here is authored `mrveiss`, so it is a correct answer to *which PRs did this account author*, read as *which PRs are mine* (#16124).

Provenance claims are the same trap, and the tell is that they describe a
*gesture* rather than an *artefact*. "I took the files wholesale, so there is no
difference to miss" is a true statement about what someone did. It is not a
statement about what the files contain — a formatter is a third party that edits
between the copy and the commit, and `black` reflowed five regions on the way in.
The reviewer hashed both copies, found they differ, read every difference, and
confirmed the load-bearing part was byte-identical anyway. **The conclusion
survived; the claim did not, and the claim was the thing offered as a reason not
to check.**

**Remedy: name the field's actual question before building on it.**

**A positive control does not catch this one, and that is why it is separate.**
Asserting a known instance is the standard defence against A, and it works because
A's failure is an empty or truncated population. Here the control passes
cheerfully — the instrument is working. A family whose remedy is the negation of
the previous families' remedy has earned its own entry.

Note the direction of all three. *No fix, so allow it. Not landed, so keep the
worktree. These are mine, so take them.* **F's benign reading is the available
one, and it points toward more work or less safety, so nothing pushes back on
it.**

### A cross-cutting rule: the output was correct, on-question, and the reader narrowed it

*(A rule that cuts across the families, not a seventh one. F covers a correct output read
against the wrong question; this covers a correct output on the right question that the
reader then narrowed. Several instances below are A's shape -- a search narrower than its
reading -- and A's remedy catches those; what this adds is the count-and-list case and the
asymmetry. Text from #15826, landed verbatim apart from two reference fixes.)*

> **When a count and a list disagree, suspect the reader before the instrument.** A tool that reports `N` findings and shows you fewer has usually shown you all of them — your filter, window, or search term removed the rest. Re-read the instrument's own enumeration block before reporting the discrepancy as a defect in the tool.

**Why this belongs in the doc rather than as another family-F instance.** Family F is *correct, complete, and about a different question* — it fires when the answer is sound and the question was not. This is the step before that: the output was both correct **and** about the right question, and the reader narrowed it. The doc's existing discriminator ("would more data change the answer?") does not catch it, because more data was already present and discarded.

**Seven instances in one day (recorded on #15826, 2026-10-02), across four sessions**, which is the argument for a rule rather than a note:

| what was searched | what it hid |
|---|---|
| `-m "…"` over `.github/workflows` | `ci.yml:419`'s marker expression, in a different quoting style — nearly concluded no workflow selects by marker, which would have *corroborated* a stale claim in #13286 |
| `autobot-slm-frontend/src/views/settings/` for a nav entry | the tab bar at `src/views/SettingsView.vue`, a **sibling** of that directory |
| a grep with 60 chars of leading context | a match near the start of a line — the padding could not fit, so a present string read as absent |
| the two advisory names already known | `axios`, the third unallowed finding, which stayed unnamed until the `Findings judged by this gate` block was read |
| a scratch-directory copy of a file | made a canonical check report clean while the real file was not |
| a regex for import **statements** | `pytest.importorskip`, which is a call |
| `ls-remote` | answered *existence*, which was not the question asked |

**The asymmetry that makes it worth a rule.** A reader-narrowed absence is harder to catch than any instrument fault, because nothing about it looks wrong: the command succeeded, the output is accurate, and the citation is real. It is hardest of all when the narrowed result **agrees with something already written down** — a stale issue claim, a prior diagnosis, an expectation — because agreement reads as corroboration and nothing prompts a second look.

**Operational form, for a guard-audit context specifically:** before reporting that a guard examines nothing, confirm the sweep's own population count and compare it against your enumeration of what it *should* reach. If the two disagree, reconcile the definitions before concluding anything about the tree — which is the same correction #15826's pass-1 audit had to make on itself, where a crude regex gave 111 of 157 guards without a floor against the meta-guard detector's own 4.

**Remedy: when a count and a list disagree, re-read the instrument's own enumeration before reporting either as a defect -- and name the filter you applied to the list.**

### An empty result that authorises is worse than one that misinforms

An empty result has two possible consequences, and they need opposite responses:

- It **misinforms a report**: someone reads a wrong number. The remedy is a correction, published where the number was.
- It **authorises an action**: a collision check clears, a cleanup proceeds, a branch is reused, a criterion is ticked. The decision has already been taken on the measurement, so a correction is not enough. **Block the action and re-take the measurement with a different instrument.**

This generalises two things already on this page: the checklist item that a population gating a decision is derived a second way, which covers gating *populations*, and F's closing note that its benign reading "points toward more work or less safety". What it adds is the split by consequence and the test below. It ranks **consequence if wrong**, not likelihood of scrutiny. Family D's point stands alongside it: a refusal is the result nobody audits, and a trusted, unaudited "no" can be the larger hazard in practice.

Two witnesses (2026-10-02, checked against `origin/main` that day). Both are family A's shape, a query narrower than its reading; what differs is what the empty result went on to permit:

| the search | the empty result | what it permitted |
|---|---|---|
| `grep` over `autobot-infrastructure/ansible/`, a directory that does not exist (the real tree is `autobot-slm-backend/ansible/`) | no hits | **an edit**, via a collision check that cleared for #17709. The surface had already carried capped-pin reversals on #17706 and #17711 (recorded on #17451), and the real tree held a third. |
| `ls` / `grep` for `components/TerminalWindow.vue` (the real path is `autobot-frontend/src/components/terminal/TerminalWindow.vue`) | no hits | **a tick**: on a closure sweep, "the flag is gone" and "I looked in the wrong directory" are the same result, and one marks a criterion delivered (caught before the tick; unfiled) |

A different cause reaches the same consequence in the 2026-09-10 worktree-ceiling instance under *A measurement can be true of the process that took it and false elsewhere*. That was a number true only in the reading process, not an empty result, and a working tree was given up on a gate read as cleared. The severity rule here applies to any measurement that authorises, whatever made it wrong.

**How to apply:** before an empty result authorises anything, name what the action would be if the result were wrong. If the answer is "something becomes permitted", the measurement is a gate and needs a second instrument, not a second look.

## Three gates, one shape

All three report two distinct states identically:

| gate | conflates |
|---|---|
| branch protection | *suite passed* with *suite never ran* (a `skipped` from a superseded run) |
| the stale-PR-object check | *waiting* with *nothing is coming* |
| same-scope batching | *should have been batched* with *deliberately sequenced on a recorded dependency* |

And a guard can fail in three escalating ways, in order of how hard they are to
notice — all producing the same green:

1. **The guard never ran.** A duplication guard scanned 2 of 5 trees, and the *trigger paths* excluded the other three, so it reported nothing rather than a passing number.
2. **The guard ran and answered an adjacent question.** A drift check enforced byte-identity between a directory and its mirror while nothing checked that every module was actually deployed. Content parity and shipping parity are different claims about the same two directories. A second, from a different domain: a dependency gate fails when an allowance names a finding the scanner *no longer reports* — a real property, verified and written up approvingly, and then read as covering a too-broad allowance. It does not. It fires only when the scanner **stops** reporting a package, so an over-broad allowance on a still-reported one never trips it. **Verifying an adjacent safety property and taking coverage from it is the same rung, not a new one.**
3. **The guard would have answered correctly and was never selected.** Three tests parse one file by path; the pre-push hook ran exactly one. It failed, which is the only reason the break was found. The guard is not defective — it is correct and loud. **The only observable is that it did not run, and "did not run" has no output.**

### E. The constraint was recorded, in-file, and the editor read past it

The families above are about instruments. This one is about reading, and it is
the one that costs most — because every remedy above assumes someone will read
what is written.

`models/database.py` sits at its size ceiling. Extracting an enum out of it hits
a two-step wall: a relative import fails because the migration runner execs the
file **by path**, and the obvious absolute fix fails one import deeper because
`models/__init__.py` pulls in `autobot_shared`, which that runner does not have.

**Both halves were already written down, in the tree, at the edit site:**

```python
# models/database.py:302
# ServiceStatus moved to top-level service_status.py (#16019) -- this file is
# AT its ceiling, and models/ would drag in autobot_shared. See that docstring.
```

and `service_status.py`'s docstring names the failing check by name. The wall was
hit twice in two months, in the same file, by two sessions — **and the comment
was already there both times.** The second author inserted an import twenty lines
away, using a script that spliced by line index, and never read the surrounding
region.

**So a better place to put the note is not the remedy.** It was in the best
possible place already: the file being edited, at the point of the edit, naming
the trap and the destination.

This is a real tension with context discipline, which says to read the slice and
not the set — locate the anchor, read a window, act. The cost is exactly this:
**a window wide enough to make the edit is not always wide enough to learn the
file is defended.**

**Remedy: prose is not a guard.** Where a file carries a constraint that a future
edit can violate, the constraint needs a mechanical check, not a comment. A test
asserting `models/database.py` imports nothing from `models.` fails at pre-push
on the first attempt and costs nobody a CI cycle. **A comment that has been read
past twice is evidence that it should be a test** — and a file that needs a
comment explaining what will break is a file that needs a test saying so.

**And the remedy has the same failure mode as the disease.** The first draft of
that guard flagged *every* first-party package import in a by-path-loaded module.
It **failed on base**: `migrations/runner.py` is loaded the same way and imports
`from migrations import utils` quite happily. Filed as written, it would have been
a test that fails on a clean tree — worse than the bug, because a guard that cries
wolf gets disabled rather than fixed.

Two facts had to be measured before the rule was right, and neither survives a
guess:

*Which loads are strict.* A `spec_from_file_location` with a **dotted** name
scaffolds a parent in `sys.modules`, so package imports resolve; one with **no
dot** has nothing behind it. Only the second is constrained — and deriving the
target list from the workflow means a fourth by-path load is covered without
anyone remembering.

*Which imports actually fail there.* Not "package imports" — only those whose
`__init__` chain reaches `autobot_shared`:

```
models       REACHES  via user_management.models.user
middleware   REACHES  via monitoring.prometheus_metrics
monitoring   REACHES
api, migrations, services, slm, user_management   clean
```

`user_management` is **clean** while `models` reaches *through*
`user_management.models.user` — a package's own `__init__` and its subpackage's
`__init__` are different files, and guessing gets that backwards.

**So a guard written from the same narrow read that caused the bug will encode the
bug.** What separated the two drafts was running the candidate against base and
finding it red on a clean tree — the second-derivation habit below, applied to the
remedy rather than to the finding.

## Two habits that catch most of it

**A known positive.** Before a count means anything, assert a case whose answer
you already have:

```python
assert found_control, "detector does not find the known instance — the result below is meaningless"
```

A floor on the *count* breaks when a population is legitimately empty, which is
every ratchet on the day it is introduced. A known positive is a claim about the
*instrument*, so it holds at any population size including zero — and it is the
one check on this page a lone author can apply.

**But one control is a control for one shape**, and that is a real limit on the
remedy this page recommends most. A narrowing pass over 136 anchored tests kept
87 and dropped one that mattered — and its positive control survived the
narrowing *because the control was of the surviving shape*:

```python
Path(__file__).parent / "nodes.py"     # the control — matched
SLM / "models" / "database.py"         # missed: the root is a module-level variable
```

A control witnesses only the form it is written in. So a control **set** needs
one case per *shape* the population takes, not one case — and a count published
after a narrowing is a count of "things in the forms I thought of".

**A second derivation, sharing neither enumeration nor matching.** Then compare
**sets, not counts**: two implementations can agree on a total and disagree on
membership.

**And a count mismatch is a prompt to compare definitions — not proof that the
lower one is blind.** This is the counterweight to everything else on this page,
which otherwise trains a reflex that is wrong often enough to cause work.

`grep "self.config = config"` finds **7**; `flake8 --select=F821` finds **5**.
Neither is blind. One counts assignments and the other counts undefined names,
and the two they differ on are exactly the two files that bind the name — so
both are right, about different questions. Reaching for "the lower number is the
broken instrument" would have sent someone fixing two files that were already
correct.

The rule is symmetric with the rest: when two instruments disagree, the finding
is in the **gap between their definitions**, and either one of them may be the
one telling the truth.

## Why care is not the remedy

Every instance on this page was found by someone actively hunting this class of
error — usually in someone else's work, in the same hour they committed it in
their own. Three examples from one night:

- A session wrote up the "produced and consumed by nothing" rule, then an hour later shipped a sweep printing `MERGEABLE` beside `shards={'queued': 12}` on one line.
- Two sessions reasoned all evening from *"the required context is `python-suite`"*. Neither listed the required contexts (#16087). It was load-bearing for every conclusion and one API call away. **An unexamined premise shared by everyone stops looking like a premise** — agreement converts it into the ground the argument stands on.
- Two sessions produced wrong figures, both inside comments that carefully enumerated *other* unmeasured quantities. **The scrutiny went to the numbers each author already doubted; the number they were confident about got none** — which is anti-correlated with where the error was, because confidence is what buys the exemption from checking.

So the remedy is mechanical, not attitudinal: name the selector, read the
behaviour, consume the result, ask what else produces a refusal — and where a
constraint can be violated by a future edit, make it a test rather than a
sentence.

## A stated gap is a finding, never a closure

The mechanics above only get used if saying **"I don't know"** is a good outcome
for the person saying it. Where an admission reads as failure, the cheapest
available move is a confident guess — and a confident guess is exactly the
input this whole page is about.

Which is not a morale argument. It is what the record shows. **The three most
valuable contributions on this board in one evening were all admissions**, and
each one prevented a wrong commit:

| the admission | what it prevented |
|---|---|
| *"I can't test whether it blocks or silently passes without a merge queue, and I won't pick the dramatic reading."* | The author was about to add `merge_group` to a shim — breaking a recorded acceptance criterion for the second time that day. |
| *"I have not established which profile a production request resolves to."* | Kept a security finding filed on what was **true** (the content ships and is served) instead of on a reachability claim nobody had checked. |
| *"My positive control did not save me — it was of the surviving shape."* | Corrected a published count, and revealed a limit in the remedy this page recommends most. |

Each cost one sentence. Each was made by someone who could have said nothing and
been believed.

**But "I don't know" is not done — it is an opening.** It means *"I need help
with this: let's research it, guide me, let's find the answer together."* An
admission is rewarded because it **starts** the conversation that solves the
problem, not because it settles it. Saying it and moving on is the same defect as
guessing, with better manners.

So the follow-through is not silence. **In an interactive session, ask right
then** — for the guidance, the decision, or the joint dig that closes the gap;
that is what the admission is *for*. Where there is nobody to ask, the existing
rules say the rest: leave the criterion **unticked** and say why; fix it in
scope or **file it**; never drop it. An admission that opens no dialog and
produces no issue has lost the finding more politely.

What the admission changes is *blame*, not *status*. The rule that partial
delivery closes nothing is about **unstated** gaps — work quietly narrowed to
what was easy. Naming what you could not determine is not a deduction from your
work, and it does not close the issue either. The two errors are opposite: an
unstated gap is a defect and a stated one is a finding, and the same missing
knowledge produces either depending only on whether someone wrote it down.

The corollary is for whoever receives it. **An admission has to be cheaper than a
guess, or the next one will be a guess** — so treat "I could not determine this"
as the contribution it is, and put the effort into the gap rather than into the
person who reported it.

## Check why the exemption exists, not the thing it names

An allowance was written for `@redocly/openapi-core`, justified by a careful
upgrade-path analysis: 1.34.19 is the newest 1.x, a fix exists at 2.51.2, and
`openapi-typescript@7.13.0` carets `^1.34.6` so 2.x is unreachable. Every clause
of that is true.

**It was also entirely beside the point.** The audit output said, one line
beneath the range:

```
@redocly/openapi-core  <=0.0.0-snapshot.1782825774 || 1.34.8 - 1.34.19
  Depends on vulnerable versions of js-yaml
```

Redocly had **no advisory of its own**. It was listed only for depending on
vulnerable js-yaml, and bumping js-yaml one patch version cleared both highs at
once. The question answered was *"is there a fixed redocly?"*. The operative
question was *"why is redocly listed at all?"*, and the scanner had already
answered it.

Two people verified the allowance — author and reviewer — and both checked the
**package the exemption named** rather than the **reason it was named**. The
justification was rigorous, which is what made it convincing, and rigour applied
one level away from the question is indistinguishable from rigour applied to it.

**Before exempting anything, read why the instrument reported it.** A finding
that arrives *through* another finding is fixed at the source, and an exemption
written for it is a permanent exemption for a condition that was never going to
persist.

## A wrong reference that resolves

Two sessions wrote an issue number before filing the issue, on the same day.

One predicted `#16135` for a follow-up and filed it as `#16139`. `#16135` exists —
it is an unrelated open issue about a 404ing landing page. A reader following that
citation arrives somewhere real, plausible and wrong.

The other — this author — wrote `(#16135)` into a commit message before filing,
then filed and **happened to get #16135.** Same act, opposite outcome, and the
difference was availability of the next id rather than anything either of us did.

**A broken reference announces itself. A valid reference to the wrong thing does
not.** It renders normally, carries a plausible title, and gets believed —
so it is the more expensive of the two by a wide margin, and it is the one that
looks fine in review.

**File first, cite second.** Never write an identifier that has not been read back
from the system that issues it. This is the same rule as the rest of this page,
applied to a number you produced rather than one you measured: a predicted id is
a claim about the world, and the world assigns ids without consulting you.

The lucky case is the instructive one. Getting away with it produced no signal at
all — no error, no correction, nothing to learn from — which is exactly why the
habit survives until the day the number is taken.

**And stating the rule does not install it.** One of those two sessions wrote
*"file first, cite second — never write an issue number I have not read back from
the API"*, and then, **in the next artefact it produced**, wrote *"Filed as
#16140"* before filing. It filed as #16140. Correct again, and correct is the
worst available outcome: a wrong number gets caught, a lucky one leaves a
citation that resolves, a closure that reads as rigorous, and a habit with fresh
evidence that it works.

The diagnosis is better than the rule it corrects. **The rule was not forgotten —
it failed where it costs something.** A citation gets written *while composing the
reasoning that needs it*, so obeying means breaking off mid-argument to go and
file. **A rule whose price is highest exactly when it applies gets skipped exactly
when it applies**, and no amount of agreeing with it beforehand changes that.

So the version that survives contact is not a stronger commitment, it is a
cheaper action: **write a placeholder, finish the argument, fill it in after
filing.** The habit has to cost less than the thing it prevents, or good intentions
are all it will ever be made of.

## A zero is a sample, not a state

`gh run list --status in_progress` returned **0** while 47 runs sat queued. Read as
a condition, that is a fleet-wide Actions stall — nothing is executing. It was not
one. `in_progress` is a short-lived state, the query caught an instant between
hand-offs, and a count taken minutes later showed **5**.

The value was correct. It was correct *about the moment it was taken*, and the
conclusion was about the system.

**Any instantaneous count of a transient state is a sample**, and a zero sample is
the one most likely to be read as a fact — because "none" sounds like a property
of the system whereas "five" obviously invites "right now?". The reading is
seductive exactly when the number is alarming.

Two cheap defences, and neither requires understanding the system:

- **sample twice, separated in time.** One zero is an instant; two zeroes minutes apart is closer to a claim
- **check the complement.** Runs *completing* proves the pool is working far better than runs in-flight proves it — and completions are durable where in-flight is not

The general form, which covers the whole of this page: **prefer the durable
signal to the momentary one.** A completed run, a merged commit, a file on disk —
these are still true when you look again. A queue position, an `in_progress`
count, a build's `latest` pointer are all photographs of something moving, and a
conclusion about the system drawn from one is a conclusion about a moment.

## A sample from the head confirms only the head

GitHub reported `NOASSERTION` for two repositories whose `LICENSE` files are
Apache-2.0. The first reading was *"the classifier is wrong, the files are
fine"* — reached by running `head -3` on a LICENSE, seeing

```
                                 Apache License
                           Version 2.0, January 2004
```

and generalising to the file.

Both files are **736 bytes**. That is the Apache-2.0 *notice boilerplate*, not the
licence text; the same project's main `LICENSE` is 11,343 bytes and classifies
without trouble. GitHub matches against full licence texts, so **`NOASSERTION` was
the correct output for a stub.** The instrument was right and the files are
incomplete — the exact inverse of the conclusion drawn.

**A truncated read answers a question about the truncation.** `head -3` establishes
what the first three lines say, and nothing whatever about line four onward. Its
danger is that on a file whose opening looks canonical it returns something
shaped exactly like confirmation, so the reader stops — and stopping is the
failure, not the command.

Two properties would have settled it in one call and neither requires reading the
file: **its size**, against a known-good example of the same kind, and **what the
consuming instrument actually matches on**. The second is the general form of
asking why an instrument reported what it did rather than checking the thing it
named.

Recorded because of when it happened: this was committed **while writing up a
finding about instruments answering narrower questions than intended**, by the
session that had spent the day finding that failure in other people's guards.
Knowing the pattern by name does not exempt the next command you type.

## A slow queue and a hung job are the same status field

Three deploys of one page produced no live site, and not one of them failed on
content:

```
a8fad32   queued ~17 min for a runner, then marked errored
            -- at the exact second the next push arrived
e1cc415   build SUCCEEDED, deploy job CANCELLED two minutes later
            -- by a POST asking for a build, sent because the row looked stuck
```

Deploys run one at a time, so **each attempt to help cancelled the work already
in flight.** The API reported every cancellation as `Page build failed.`, duration
`0`, error detail `null` — indistinguishable from a genuine failure, and it sent
two sessions looking for a defect in a page that had built cleanly.

**The status field cannot tell a slow queue from a stuck job.** Both show a row
that has not moved. And the intuitive response to "not moving" — retry, re-request,
re-push — is precisely the action that destroys the in-progress attempt. The
instinct is not merely useless here; it is the mechanism of the failure.

So the question is not *"has this stopped moving?"* but **"is anything working on
it right now?"** — a question about a *runner*, which a status field does not
answer and a queue-aware view does:

| reads | answers |
|---|---|
| `pages/builds` status | what someone recorded, including cancellations, as "failed" |
| `gh run list` | whether a runner has actually picked the job up |
| the live URL | whether it landed |

**Where an operation is exclusive, the cost of a wrong nudge is not a wasted call
— it is the destruction of the attempt that was about to succeed.** Push once,
then leave it alone long enough for the queue to be the explanation.

## "Latest" is not a fixed referent

A watcher polled `/pages/builds/latest` waiting for one build and reported
**"still building"** for its whole lifetime. The build it was waiting on had
**errored**. A second push arrived, `latest` re-pointed to the new build, and the
watcher — which had never held a SHA — saw an unbroken run of `building`: first
one build, then a different one.

```
12:13:36  a8fad32   errored     <- never observed
12:22:01  e1cc415   building    <- what "latest" became
watcher:  building, building, building, ... TIMEOUT
```

**The failure was not missed through inattention. It was overwritten.** The
watcher was reading a pointer, not a thing, and nothing in the response says
which build the status belongs to unless you compare `.commit` yourself.

Related to the endpoint returning a *superset* of what you meant, and worse in
one respect: there the extra rows are visible and you can filter them. Here the
row you wanted is simply gone from the answer, replaced by one that looks the
same. And the direction is the dangerous one — a superseded failure reads as
**still working**, which prompts waiting rather than investigating.

**Key a watch to the identity you care about, never to a positional alias.** Match
the build by `.commit`, the check-run by `name` plus `started_at`, the PR by SHA.
Any endpoint whose name is a superlative — `latest`, `head`, `current` — answers
*"what is at this position now"*, and the position is not what you were asking
about.

## Compression drops the qualifier, with or without a relay

An issue reported, correctly and in these words, *"a scoped absence"*: within
`autobot-backend/judges/`, nothing imports `ResponseQualityEvaluator`. Its author
anticipated the misreading and named two real importers in the body.

Relayed to a second session, the path fell out — *"six judge modules and not one
importing it"*. Relayed again to a third, it arrived as **nothing imports it**.
Measured on base: **eight importers**, including the production KB compaction
path the neighbouring issues are about. Zero within `judges/`, exactly as filed.

**The remedies are opposite.** *Nothing imports it* is dead code: revive or
delete. *The judge modules reimplement it* is duplicated live code: converge onto
the one that works. So the relay did not merely lose precision — it substituted
the weaker argument while making it sound more dramatic.

The drift has a direction, and it is not symmetric:

| | |
|---|---|
| the scoped claim | longer, needs a qualifier, invites "which directory?" |
| the absolute claim | shorter, more striking, self-contained |

Everything that makes a sentence survive retelling also strips its scope. Nobody
adds a path back in.

**And it is not a transmission defect.** The tidiest instance had no relay at all:
a research document stated its claim bounded — *"nothing in the source's loop
design is ahead of ours"*, six named axes, `file:line` evidence — and the index
row summarising it said *"our loop design is ahead on every axis"*. Same session,
same document, same sitting. Nothing was retold and the bound was still lost.

So the mechanism is **compression**, and a relay is only the case where it happens
repeatedly. Any act of shortening selects for the version without the qualifier,
because the qualifier is the part that costs words and invites a question.

Two places this bites hardest, both being *summaries of something more careful*:

- **an index row**, which is the surface people scan to decide whether to open the document — so the scoping ends up in the file they then do not read
- **a message forwarding a finding**, where each hop can shed the qualifier and none can recover it

The remedy is the same in both: **the summary carries the bound, or it is not a
summary of that claim.** Where a shortened form cannot hold the qualifier, the
honest move is to quote the original sentence rather than compress it — a longer
row is cheaper than an unbounded claim on the surface most likely to be read
alone.

## A number that keeps being wrong and never changes a conclusion

One count was stated four times by three sessions and was wrong three of them:

```
 6   counted from the top-level layout by eye
11   partial count
14   glob `*package.json` matched `browser-package.json` -- a name that ENDS with it
     (retired in #19825; the browser worker's manifest is `autobot-browser-worker/package.json`)
13   measured
```

Four different causes, each produced by someone looking straight at the number,
**immediately after watching the previous count fail.** Care was not the variable;
it was maximal every time. Enumeration is where attention goes and transcription
is where it breaks.

**The tell is that being wrong never changed a conclusion.** The total was never
the relevant denominator — three of those workspaces have no lockfile, so the
audit could not run in them whatever the total said. The load-bearing figures,
*seven auditable, one audited*, were correct in every version.

So the remedy is not to count more carefully. **It is to delete the number.** A
figure that cannot change the decision does not earn its place beside one that
can, and its presence is not neutral: it is the part a reader checks, and getting
it right feels like having checked the claim.

Before publishing a count, ask which decision moves if it is wrong. If none does,
it is decoration with the texture of evidence.

## A detector built from what was found inherits its vocabulary

Naming the selector governs an **empty** result. This governs a **positive** one,
and they are mirrors: a detector written from the instances someone already found
will match those instances and nothing else, then report a confident zero over
everything phrased differently.

A guard forbidding refusal-suppression in shipped prompts was written from the six
strings in the tree. Probed by a session that had not seen the pattern, against
fourteen phrasings absent from it:

```
live strings      6/6   found
unseen phrasings  0/14  found
```

Every branch was anchored on the lemma `refuse`/`refus`. The fourteenth was the
shipped line **with one word changed**, and it passed clean. After rewriting to
two factors in proximity — a suppression marker near an obligation verb, or near
a safety noun — the same corpus scored **17/17**.

**So measure recall against phrasings that are not in the tree yet**, and keep the
corpus in a **separate file from the pattern**. A detector holding its own exam
invites the fix that makes the test pass; split, editing the detector and editing
what it must catch are two files in the diff.

The general form: *"broader than the strings I found"* is not the same as
*"broad enough"*. The first is measured against a population the instrument
already saw.

## Satisfying a check must not cost what the check protected

The cheapest way to turn a red green is usually to delete the thing being
measured. It works, it is fast, and it destroys the value the check existed to
defend — leaving a green that is worse than the red.

A comment failed the line-number citation guard:

```diff
- # `parse_npm_audit` (pipeline-scripts/security_scan_gate.py:100) keys a
+ # `parse_npm_audit` in pipeline-scripts/security_scan_gate.py keys a
```

Deleting the citation outright would also have passed. It would also have removed
the reader's route to *where* the allowance is coarser than it looks — which was
the entire reason the sentence existed. **The guard forbids line numbers because
they rot silently; it does not ask you to stop telling people where to look.**
Keeping the symbol and the file, and dropping only the number, satisfies the rule
and preserves the pointer — now invalidated only by a rename, which is loud.

The same test applies to any red:

- A test asserting a weak value (`1008`, `None`, `[]`) is fixed by asserting the **reason**, not by deleting the assertion.
- A guard flagging a real exemption is fixed by **recording** the exemption, not by narrowing the pattern until the tree looks clean.
- A ratchet that will not shrink is fixed by doing the work, not by raising the baseline.

**Ask what the check was defending before choosing how to satisfy it.** The
question is not *"what makes this pass"* — deletion always makes it pass. It is
*"what does this check exist to preserve, and does my fix still preserve it?"*

## An exemption is a blind spot you can read

A guard's blind spots and its exemptions are the same surface. **Only one of them
is written down.** An exemption is a line of code, so it gets a comment, a diff
and a reviewer. A blind spot is the *absence* of a line, so it gets none of the
three — and every mechanism we have for catching a bad decision operates on
things that were written down. That is why the trigger-path
half of a missed-trees guard mattered more than the scan half — a narrow scan
leaves a number someone can question, a trigger that never fires leaves no row at
all.

Which makes the direction of an exemption error worth stating:

| exemption error | consequence | lifetime |
|---|---|---|
| too **narrow** | a red | usually short |
| too **broad** | a **green** | indefinite |

**But "narrow fails loudly" is not the same as "narrow fails informatively", and
the difference decides whether it is self-correcting.** A batching gate rejected a
rationale section that was present and filled, because its parser treats any line
starting with `#` as the next heading and the section opened with an issue
reference — `#15961 alone…`. The hint said *add a section* to an author who had
added one. The natural response is to reword until green, which is what happened,
and that response leaves no trace: every previous author who hit it fixed it
silently, so the same gate taught the same wrong lesson twice.

A red with a misleading cause is repaired by working around it. So the loud half
of the asymmetry only pays out when the message names the real cause — which
means a gate must distinguish *no section found* from *section found but empty*,
and a failure explainer must distinguish *this failed* from *I cannot tell which
of these failed*.

**A failure explainer that guesses is worse than one that says it does not know.**
This codebase already says it better than this page can, in a shipped prompt:
*"Providing plausible-sounding but fabricated information is worse than saying
'I don't know.'"* Fabricating a cause makes the author look competent for
exactly as long as it takes someone to act on it; admitting the gap is what lets
a second person find the answer, which — as every entry on this page shows — is
the only thing that ever finds it.

**And for an agent, a wrong answer is not an opinion — it is an action.** A
person who fabricates a cause is embarrassing until someone checks. An agent
that fabricates one *executes* it, at machine speed, against the environment it
depends on to keep working.

That is not hypothetical here. A commit message body written to explain a Redis
finding contained the commands it was describing, in backticks. The shell did
not quote them — **it ran them**, launching a `redis-server` that then died on an
already-bound port, and the claim being explained was itself wrong and had to be
withdrawn publicly. One unchecked sentence became a state change on the host,
inside the act of documenting it.

The failure modes compound in the dangerous direction: a fabricated cause
produces an action, the action produces new state, and the new state is then
read as evidence. **The blast radius of a guess scales with how much the guesser
can do** — which, for anything running here, is a great deal. `--body-file`, and
say what you do not know.
One that asserted a threshold breach on *any* job failure printed a confident
wrong number to change, on top of a real failure. Manufacturing a false cause is
worse than reporting none, because **a guess laundered through an explainer stops
being a hypothesis and becomes an instruction.**

The escalation is what a reader then does with it. That explainer printed a wrong
number and was caught on the same run. A worse instance the same day: a check's
*name* was read as its cause — `Check same-scope batching` failing was diagnosed
as a missing rationale section, without reading the parser — and relayed to the
author as a fix. The section was already present; the parser was reading `#15961`
as a markdown heading. The advice would have produced a no-op commit and sent its
recipient hunting through their own prose for a defect that was in the gate.

One printed a wrong number. The other would have produced a wrong commit. **The
manufactured cause survived contact with a reader and directed real work**, which
is the property that makes this worth a section rather than a footnote.

## A control drawn from the detector's own model tests the model against itself

"Add a positive control" is standard advice here and it is **not sufficient**.
A control proves the detector fires on a case *the author already imagined*. If
both controls come from the same mental model as the detector, they can only
confirm it.

**Worked instance (2026-09-10).** A router-auth sweep reported 30 ungated routes,
then 15, then fewer — wrong every time, always in the same direction. Two
controls were run, one gated and one ungated, and **both passed while the sweep
was wrong**, because both were shapes the regex already matched.

The cause: this codebase gates four ways — router-level
`APIRouter(dependencies=[...])`, per-route `Depends`, **inline in the handler
body** (`authenticate_websocket` called directly at `api/websockets.py:694`), and
middleware. Each detector modelled fewer mechanisms than exist, and each set of
controls was drawn from the same list.

So the rule is **a control per mechanism, not a control per direction**. Before
writing controls, enumerate the ways the thing being detected can appear —
independently of how the detector looks for it. A mechanism nobody listed is a
mechanism no control covers, and the sweep reports clean over it.

The corollary is uncomfortable and worth stating: *you cannot validate a detector
using only cases you thought of while writing it.* The gap has to be closed by
reading the domain, not by adding more of the same tests.

## The report and the thing reported have separate sources

A measurement has two halves: the read, and the sentence about the read. When
the sentence is not **derived from** the read, it can be right while the read is
wrong, or print unchanged while the read says the opposite. Nothing in the
output distinguishes the two — a label that never consults its data looks
exactly like one that did.

**Worked instance (2026-09-10) — a legend composed before the data existed.**
A session checked whether a service imported a shared package, in one command:

```bash
git grep -lE '...' -- 'autobot-slm-backend/**' | head -5
echo "   (empty = it does not)"
```

The grep returned **six** hits. The legend printed anyway, because it is a
constant. The session read its own legend as the result, concluded "zero
modules import it", and wrote that premise into a PR as the reason for
hand-rolling a reader that already existed in the shared package. The true
count was 131.

**The tell is that the interpretation was written before the data was seen.**
`(empty = it does not)` is a claim about a result that had not been produced
yet, placed where the result would appear. It is not carelessness — the two
sentences came from different sources, and only one of them was measuring.

**Worked instance (2026-09-10) — a gate reporting on the wrong artefact.**
`[pre-push OK]` describes the **working tree**; the thing being pushed is the
**commit set**. A `--amend` aborted by the formatting hook leaves edits staged
but uncommitted, so pre-push ran the suite against the correct files on disk,
reported all-pass, and pushed a commit that did not contain them — the same
test had failed on that exact committed content minutes earlier (#16195).

Worse than a missing gate: a gate that runs, passes, and describes a different
artefact is **evidence-shaped**. And the repo's own formatting hook manufactures
the staged-but-uncommitted state, so the mechanism that creates the hazard is
the one that also makes the report look earned.

**A third instance is the section below** — a parenthetical whose source is the
reader's environment rather than the measured value, so it prints in one process
and not another while the number it annotates is identical.

**How to apply:**

- **Make the label a function of the data.** Print the count, not a word for the
  count — `echo "hits: $(printf '%s\n' "$out" | grep -c .)"` cannot disagree
  with `$out`. A legend that is a string literal is not a finding, it is
  decoration.
- Never compose the interpretation in the same breath as the query. If the
  sentence would be identical whatever the query returned, it is not reporting.
- For any gate, ask **which artefact its verdict was computed from**, and
  whether that is the artefact the verdict will be read as being about. Working
  tree vs commit, latest run vs required context, resolved version vs declared
  range, process environment vs subject.
- Where a report cannot be derived from the read, say what it was derived from
  in the report itself. `[pre-push OK]` costs nothing to make honest:
  `[pre-push OK — working tree, not HEAD]`.

## A measurement can be true of the process that took it and false elsewhere

When an input is **environmental**, a number describes the reader as much as the
subject — and two correct readings can disagree without either being wrong.

**Worked instance (2026-09-10).** Two sessions read the same worktree ceiling.
One saw `ceiling: 19 (floor 8, pinned by WORKTREE_CAP)`; the other's deny said
`19 live, ceiling 8`. The parenthetical is
`${OVERRIDE:+, pinned by WORKTREE_CAP}` — **it prints only when the variable is
set in the reading process**. One session held the override and the other did
not. Both numbers were accurate; neither described the other's session.

Acting on it caused real loss: the session with the *lower* ceiling was told its
gate had cleared, and had already given up a working tree on the strength of it.
The gate is `count >= ceiling` — a **global** count against a **local** ceiling —
so retiring a tree could never have helped it.

**How to apply:** when passing a measured number to someone else, say where it
was measured, not just what it says. When receiving one, ask what in the reader's
environment could change it. Environment variables, tool versions, auth scope,
working directory and shell state all qualify. This is family F with a twist —
both readings are right, and it is the *scope* that differs, so neither party has
an error to find by re-checking their own work.

## Green CI is not a met acceptance criterion

They answer different questions. CI asks *do the tests pass*. An acceptance
criterion asks *is the thing it describes true of the merged tree*. A change can
satisfy the first completely while leaving the second untouched.

**Worked instance (2026-09-09).** A PR extracted check-run grouping and
pagination into a shared helper, shipped **43/43 green**, and said
`Closes #16120`. That issue's second criterion is *"every sweep, gate and status
reader calls it — no direct `check-runs` query remains outside it"*. The module
had **zero production callers**. The tests were green because the new unit tests
passed in isolation; nothing proved the extraction had replaced anything.

The defect the PR opened with as its own motivating evidence — a `failure` at
07:54 superseded by a `success` at 09:10 being reported as a current red —
**survived the merge**, because the grouping fix sat in a module nothing
imported. Only the pagination half had reached the call site.

**How to apply:** for any criterion of the form "X calls Y" or "no Z remains",
the evidence is a **grep over the merged tree**, not a green check. Write the
grep into the criterion when filing, so the closing comment can paste its output.
A test suite that only exercises new code cannot tell you the old path is gone.

## Checklist

- [ ] The sentence reporting a result names the selector that produced it
- [ ] A known positive is asserted before any count is read
- [ ] Any population -- or empty result -- that gates a decision was derived a second way, and the **sets** compared; name the action it authorises first
- [ ] Every check's output is read by a following line, or deleted
- [ ] For any refusal: what else produces this, and does it want the same action?
- [ ] For any field read as evidence: would more data change this answer? If no, name the question it actually answers
- [ ] When a count and a list disagree: re-read the instrument's own enumeration before calling the tool wrong
- [ ] For any exemption: it is narrow, and the red it produces names its real cause
- [ ] For any acceptance criterion: ticked against a behaviour, never a name
- [ ] Before editing a file that carries a constraint comment: the constraint is a test, or you have read the region around your edit
- [ ] A new guard was run against a clean base and found green there, before it was trusted to find anything
