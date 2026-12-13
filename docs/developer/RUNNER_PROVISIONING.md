# Self-hosted runner provisioning

What a CI runner host needs beyond the GitHub runner agent itself, and why.

## Run this on each runner host

```bash
scripts/provision-runner-host.sh --check    # reports gaps, changes nothing
scripts/provision-runner-host.sh --apply    # installs what is missing
```

Idempotent — every step checks before acting. `--check` exits non-zero when something is missing, so it works as a gate.

Runner hosts are listed in [`scripts/runner-watchdog-inventory.yaml`](../../scripts/runner-watchdog-inventory.yaml), the SSOT for which runners exist.

## Why a runner needs Python installed at all

`actions/setup-python` resolves a version by downloading a build from `actions/python-versions`. That publisher ships builds for **LTS Ubuntu only** — 22.04, 24.04, 26.04. The runners are on 25.10, a non-LTS release, so there is nothing to fetch and the step fails outright (#15313):

```
##[error]The version '3.14' with architecture 'x64' was not found for Ubuntu 25.10.
```

GitHub-hosted runners never hit this: their images ship the tool cache pre-populated, so `setup-python` finds 3.14 locally and never downloads.

[#15314](https://github.com/mrveiss/AutoBot-AI/pull/15314) made `.github/actions/setup-python-ci` branch on `runner.environment` — on a self-hosted runner it uses the interpreter already on `PATH` instead of downloading. That turns an impossible download into a clear error, but it only succeeds once the interpreter is actually installed.

## Why a venv is not enough

`python3.14 -m venv` **requires python3.14 to already exist**. A venv is not an interpreter: it copies or symlinks one and writes a `pyvenv.cfg` naming it. Create it with 3.13 and you get a 3.13 environment.

So the order is always: install the interpreter, then build the venv. That is the same order the rest of the platform already uses — `install.sh:396-406` installs `python3.14` from deadsnakes, and the backend ansible role then runs `python3.14 -m venv`.

## Why deadsnakes rather than changing the runner OS

Moving the runners to an LTS release would also fix this, and fixes the whole class for every tool-cache-backed action (`setup-node`, `setup-go`, …). It is the broader fix and is tracked in #15313.

The deadsnakes PPA is the narrower one, and it is what the rest of the platform already uses. It publishes for non-LTS releases, so the runner OS does not have to change. Every other AutoBot host gets its Python this way.

## What "provisioned" means today

| Requirement | Why |
|---|---|
| `python3.14` on `PATH` | `setup-python-ci` resolves the **versioned binary by name**; a default `python3` that happens to be 3.14 does not satisfy it |
| `python3.14-venv` | separate package on Debian/Ubuntu, and it fails at *use* time rather than install time |
| `python3.14-dev` | headers, for packages that build native extensions |

That is the whole list. `setup-python-ci` builds a **venv** from that interpreter inside `RUNNER_TEMP` and puts it first on `PATH`, which means the host needs no pip of its own and no `PATH` edit:

- **PEP 668 does not apply.** Debian/Ubuntu mark system Python installs externally-managed, so `pip install` into system site-packages is refused. Installing into a venv is the route the error message itself recommends. This was observed as an *intermittent* failure: one runner refused, its sibling did not, because the two hosts had been provisioned differently — so a job passed or failed depending on which runner picked it up.
- **pip comes with the venv.** `python -m venv` runs `ensurepip` internally, so the venv has pip even when the system interpreter does not.
- **Console scripts land in `$VENV/bin`**, which is on `PATH` by construction — no user script directory to chase.
- **Nothing is installed outside `RUNNER_TEMP`.** Runners stay in their default GitHub configuration; the venv dies with the job.

### Why this one is hard to diagnose

A step that shells out to a missing binary often swallows the `command not found` — `enforce-precommit.yml` routes it into a warning branch and still reports success. The failure then surfaces in a *later* step as something unrelated:

```
line 17: pre-commit: command not found          <- the real cause, in a step that PASSED
check-precommit-hooks-executed: FATAL -- no hook result line in the captured output.
```

Read "no hook ran" as "the hook runner was not found", not as a hook problem.

This is now handled by the action rather than by host configuration, so it should not recur — but the diagnosis above is worth keeping, because the same swallowing pattern hides any missing binary.

**Node** is also not a host requirement. A pre-commit hook shells out to `node`, which hosted images ship and self-hosted runners do not — so `enforce-precommit.yml` runs `actions/setup-node` itself. That works where `setup-python` does not, because Node publishes generic `linux-x64` tarballs rather than per-distro builds, so a non-LTS runner OS is irrelevant to it.

The general rule this suggests: when a tool is missing on a runner, check whether its `setup-*` action distributes OS-agnostic binaries. If it does, add the action and leave the host alone.

Docker is deliberately **not** listed. Image builds stay on GitHub-hosted runners, where Docker and buildx ship preinstalled and hosted concurrency is worth more than runner locality (#15310).

## Runner pools: heavy work and summary gates (#23074)

A trusted run routes every job through one decision in `ci.yml` (`changes` → `route` step), and the decision has two outputs:

| Output | Label | Jobs |
|---|---|---|
| `runner` | `autobot-heavy` | every real-work job: shards, short-check, provisioning, frontend, the reusable gates |
| `gate_runner` | `autobot-light` | the summary gates (each job whose steps use `.github/actions/gate-verdict`) |

Both outputs are `ubuntu-latest` on an untrusted run. A summary gate only queues once all its upstream jobs are done. When several landing stacks run at once, the oldest job queued for the heavy pool wins, so a finished stack's gates used to wait behind sibling stacks' shards.

- **Dedicated runners:** the `autobot-light` label has 4 small runners of its own, so up to 4 gates run in parallel and each starts in seconds.
- **Fallback:** the heavy runners also carry `autobot-light`, so a gate still runs if the light runner is offline.
- **Same provisioning as the heavy runners:** the light runners share the host tool cache, `jq` and `python3.14`, and the gates need all three (`setup-gh`, `setup-python`).
- **The light runner must never carry `autobot-heavy`.** Shard memory budgets assume only heavy runners take shards.
- **Guard:** `repo_tests/ci_sidepiece_every_job_22975_test.py` keeps both routes in step and finds the gate set from the workflow itself.

### Shard overflow (#23081)

The python-suite shards route one by one. The `route` step emits `shard_routes`, which python-shard's matrix attaches through `include`.

- **Pool:** shards 1 to `HEAVY_RUNNER_CAPACITY` (a repository variable; 2 = what the host's memory holds at once) of a trusted run.
- **Hosted:** every later shard runs on GitHub-hosted runners in parallel, so a stack's shards no longer serialise behind each other.
- **A hosted shard:** maps Redis on the fixed port and passes `trusted: false`, so it never publishes the host venv cache.
- **Unset or non-numeric:** every shard of a trusted run stays on the pool.
- **Guard:** `repo_tests/ci_shard_overflow_23081_test.py` runs the route script itself.

## Pre-stack check of one pull request (`pr-precheck.yml`, #23083)

A pull request's own tests used to run first inside a landing stack, where one PR's defect cost every other PR in the stack a 30 to 60 minute run. `pr-precheck.yml` runs only the tests the PR touches, in about ten minutes, before it joins a stack.

* **Hosted only.** Its two jobs are `runs-on: ubuntu-latest` and never the self-hosted pool, so it runs beside a landing stack instead of queueing behind it. `repo_tests/pr_precheck_workflow_23083_test.py` pins that, the 35 minute job bound (every step carries its own `timeout-minutes`, and their sum plus 1 minute of margin must fit inside it; a usual run takes about ten), and that pytest and vitest only ever receive the selected files.
* **Dispatch.** `workflow_dispatch` with `pr_number` and `head_sha`. The `control` job, the only one with `actions: write` and one that runs no pull-request code, has `pr-context` validate the head as for `ci.yml`: a run whose commit or live head differs from `head_sha` is cancelled, and a fork head runs only from the coordinator's `ci/pr-<N>` mirror after owner approval. The test job (`needs: control`) holds read scopes only. No secrets.
* **Merged onto main.** After `pr-context`, it fetches GitHub's `refs/pull/<N>/merge`, retries while the ref is stale, refuses a merge whose second parent is not `head_sha` or whose first parent is not the `origin/main` fetched with it (a merge built on an outdated main), a moved head or a base that is not `main` (the pins are read together with `mergeable` and checked before `false` is read as a conflict), and one whose pull request's base (the API's `base.ref`, never commit ancestry: this repository squash-merges, #15036) is not `main`, and tests that merge commit; the changed files are `pr-merge^1...pr-merge^2`. A PR that does not merge (`mergeable == false` or no merge ref) gets the verdict `conflict` and fails; a stale ref is refused (`merge: stale`), and no usable ref although `mergeable` was not `false` is `infra` (`merge: ref unavailable`), both verdict `fail`. New lookup attempts stop after `MERGE_LOOKUP_BUDGET_S`, every network call in it is wrapped in `timeout -k` (`MERGE_CALL_TIMEOUT_S`), and the step has its own 3 minute timeout. `main` is fetched with the explicit refspec `+refs/heads/main:refs/remotes/origin/main`.
* **One selection.** `pipeline-scripts/targeted_tests.py` (`select`): the PR's changed test files; the siblings `<name>_test.py` / `test_<name>.py` of changed sources, beside them and under a `tests/` beside them; every test file that imports a changed source module (`import <mod>`, `from <mod> import`, `from <pkg> import <name>`, the dotted name resolved against `pytest.ini` `pythonpath`; never truncated); the guard test rows (`GUARD_TESTS`, the same rows as stack-land's `--precheck-targeted`); and, per frontend package, `vitest related` on the changed files (a `libs/autobot-ui` change selects both packages; a `vite.config.*` / `vitest.config.*` file is never a target, because vitest's default `forceRerunTriggers` would run every spec on it, so a config-only change is `nothing-to-check`). A vitest run that executes no test (exit 0 with an empty report, or no report) is a no-op, never a pass; an unreadable (truncated) report is a red step beside the exit code. Test files that import a changed module relatively (`from .x import y`) are resolved from their own package, and a changed package `__init__.py` also selects the importers of its child modules. Git path lists are read NUL-delimited and the selection lists are handed to the runner NUL-delimited. ffmpeg and tesseract are provisioned by the shared `setup-python-suite` install step whenever backend tests are selected. An empty selection is the verdict `nothing-to-check`: **not a pass**. The job is green but the PR is unchecked, the artifact never says `pass` for it, and a consumer must treat it as unchecked. The same holds for `too-broad`: a pytest part with more than `PR_PRECHECK_MAX_TESTS` (default 150; `PR_PRECHECK_MAX_SLM_TESTS`, default 40, for the SLM session) test files, typically from a hub module, does not run; the count and cap are in the artifact's `selected.too_broad`, and the frontend selection still runs. A run where every selected test was deselected by `-m` and no other step ran is also `nothing-to-check`. A malformed cap variable fails `select` naming it. The artifact's `steps` maps each run step to its exit code. SLM backend tests match only SLM and shared module names, other tests only backend and shared ones (the two backends reuse `api`/`services`). Each test step has its own env-backed budget (backend pytest 340 s, SLM pytest 120 s, vitest 130 s per package, the packages in sequence), enforced by `timeout -k` (`KILL_GRACE_S`, 10 s, so a process that ignores TERM is killed), and a step `timeout-minutes` of that plus the grace and one minute; a slow run ends with an exit code (124, or 137 after a forced kill) the verdict sees; a missing selection or a failed selection step fails the verdict. Every selected step must report an exit code (a missing one is `<step>: did not run`, verdict `fail`), a failed setup step fails the verdict, and pytest exit 5 is tolerated only when pytest printed "no tests ran" (recorded in the artifact's `notes`). The job carries the same hosted Redis service container as ci.yml's python shards.
* **Result.** Every run that gets past the `control` job uploads the artifact with a verdict that is not `pass` on any failure (an unreadable GitHub or a timed-out lookup is `fail`, merge state `infra`); every step of the job has its own `timeout-minutes`, which sum to 33 minutes inside the job's 35 (a usual run takes about ten), so a job-level cancel never pre-empts the verdict step. **A consumer must treat a missing artifact as not-pass**: only a run cancelled or killed outside those bounds leaves none. The artifact `pr-precheck-result` holds `{pr, head_sha, selected, failed, verdict, notes}` (`verdict` is `pass`, `fail`, `conflict`, `nothing-to-check` or `too-broad`); the job fails on `fail`. dev-skills stack-land reads it (dev-skills #178).

## Verifying

After provisioning, confirm a job actually landed on a runner rather than falling back:

```bash
gh api repos/:owner/:repo/actions/jobs/<job-id> --jq '.runner_name'
```

A green check alone does not prove it ran self-hosted.
