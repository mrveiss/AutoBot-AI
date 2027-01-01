# Self-hosted runner provisioning

What a CI runner host needs beyond the GitHub runner agent itself, and why.

## Run this on each runner host

```bash
scripts/provision-runner-host.sh --check    # reports gaps, changes nothing
scripts/provision-runner-host.sh --apply    # installs what is missing
scripts/provision-runner-host.sh --check --laptop-power   # also the laptop power rows (opt-in)
```

Idempotent — every step checks before acting. `--check` exits non-zero when something is missing, so it works as a gate.

Runner hosts are listed in [`scripts/runner-watchdog-inventory.yaml`](../../scripts/runner-watchdog-inventory.yaml), the SSOT for which runners exist.

## Why a runner needs Python installed at all

`actions/setup-python` resolves a version by downloading a build from `actions/python-versions`. That publisher ships builds for **LTS Ubuntu only** — 22.04, 24.04, 26.04. On a non-LTS host there is nothing to fetch, so the step fails outright. That was #15313, when the runners were on 25.10:

```
##[error]The version '3.14' with architecture 'x64' was not found for Ubuntu 25.10.
```

A host's release is not recorded here, because a reinstall changes it. Read `/etc/os-release` on each host ([Runner host OS](RUNNER_WATCHDOG.md#runner-host-os-15313)).

GitHub-hosted runners never hit this: their images ship the tool cache pre-populated, so `setup-python` finds 3.14 locally and never downloads.

[#15314](https://github.com/mrveiss/AutoBot-AI/pull/15314) made `.github/actions/setup-python-ci` branch on `runner.environment` — on a self-hosted runner it uses the interpreter already on `PATH` instead of downloading. That turns an impossible download into a clear error, but it only succeeds once the interpreter is actually installed.

## Why a venv is not enough

`python3.14 -m venv` **requires python3.14 to already exist**. A venv is not an interpreter: it copies or symlinks one and writes a `pyvenv.cfg` naming it. Create it with 3.13 and you get a 3.13 environment.

So the order is always: install the interpreter, then build the venv. That is the same order the rest of the platform already uses — `install.sh:396-406` installs `python3.14` from deadsnakes, and the backend ansible role then runs `python3.14 -m venv`.

## Why deadsnakes rather than changing the runner OS

An LTS release on the host also avoids this, for every tool-cache-backed action (`setup-node`, `setup-go`, …). It is the broader fix #15313 preferred, but it is chosen when a host is installed, and this repository cannot apply it.

The deadsnakes PPA is the narrower one, and it is what the rest of the platform already uses. It publishes for non-LTS releases, so the runner OS does not have to change. Every other AutoBot host gets its Python this way.

## What "provisioned" means today

| Requirement | Why |
|---|---|
| `python3.14` on `PATH` | `setup-python-ci` resolves the **versioned binary by name**; a default `python3` that happens to be 3.14 does not satisfy it |
| `python3.14-venv` | separate package on Debian/Ubuntu, and it fails at *use* time rather than install time |
| `python3.14-dev` | headers, for packages that build native extensions |

That is the whole list **for Python**; the host settings that keep a runner alive under shard load are in [Host settings that keep a runner alive](#host-settings-that-keep-a-runner-alive-23208). `setup-python-ci` builds a **venv** from that interpreter inside `RUNNER_TEMP` and puts it first on `PATH`, which means the host needs no pip of its own and no `PATH` edit:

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

## Host settings that keep a runner alive (#23208)

These used to be applied by hand on each host and existed only there, so a new pool host was built from memory. `scripts/provision-runner-host.sh` now writes and verifies each one; `--check` reports every row per runner unit and exits non-zero on any gap, `--apply` fixes them and re-checks. Units are the `actions.runner.*.service` units of the host. The steps live in `scripts/lib/runner_provision_*.sh`; `repo_tests/provision_runner_host_check_test.py` runs the script against a fake host.

| Row | Why it is needed | Where it is written |
|---|---|---|
| `MemoryMax`, `MemorySwapMax`, `OOMPolicy=continue` | The default `OOMPolicy=stop` stops the whole runner service on one worker OOM. `MemoryMax` is 90% of host RAM and `MemorySwapMax` a quarter of it (`RUNNER_MEMORY_MAX_MB`, `RUNNER_SWAP_MAX_MB` override) | systemd drop-in `10-autobot-ci.conf` per unit |
| `PrivateTmp=no`, `BindPaths=<disk dir>:/tmp`, `ExecStartPre` wipe | Where `/tmp` is tmpfs, job temp files are charged to the runner cgroup as shmem and never freed; this caused the repeated OOMs of 2026-12-08. The disk dir (`RUNNER_DISK_TMP_ROOT`) is wiped on every start | the same drop-in; the dir is created by `--apply` |
| `PYTEST_XDIST_AUTO_NUM_WORKERS`, `RUNNER_TOOL_CACHE` | `-n auto` starts one ~2 GB worker per core, so the worker count is the smaller of the core count and what `MemoryMax` holds (`RUNNER_WORKER_MB`, `RUNNER_XDIST_WORKERS`); the tool cache is shared across runners (`RUNNER_TOOL_CACHE_DIR`) | the runner directory's `.env` |
| Tool-cache Python | When the OS ships the same `libpython3.14`, an interpreter that resolves the OS copy loads a mismatched stdlib and loses pip. `--apply` verifies a python-versions archive (`RUNNER_TOOLCACHE_PYTHON_ARCHIVE`, `RUNNER_TOOLCACHE_PYTHON_VERSION`) against the pinned SHA-256 in `RUNNER_TOOLCACHE_PYTHON_SHA256` (downloaded to a temp file first, never piped into `tar`), unpacks it, and runs `ensurepip` with `LD_LIBRARY_PATH=<x64>/lib`; the check imports pip with the interpreter as a job runs it | `<tool cache>/Python/<version>/x64` |
| Hosted-image packages (`RUNNER_APT_PACKAGES`: `tesseract-ocr`, `ffmpeg`, `ansible`, `jq`, plus `build-essential`, `python3-dev`, `pkgconf` and the pillow codec `-dev` packages that the `setup-python-suite` preflight checks for) | Any gap is a red shard, or a red preflight on every suite job | apt |
| Laptop power (`--laptop-power`) | One lid close takes the runner offline. Covers the logind drop-in (lid and idle ignored), the desktop power manager (dconf: never sleep) and the masked `sleep`, `suspend`, `hibernate` and `hybrid-sleep` targets | `/etc/systemd/logind.conf.d`, `/etc/dconf/db/local.d`, systemd masks |

A changed drop-in takes effect when the unit restarts; `--apply` runs `daemon-reload` and says so, but never restarts a runner that may be mid-job. If no tool-cache Python is present and no archive, version and digest are given, `--apply` fails that row with the variables it needs rather than skipping it; a digest that does not match is refused and nothing is extracted. A tool-cache Python that cannot import pip is reinstalled over with the same variables, not left in place.

## Runner pools: heavy work and summary gates (#23074)

A trusted run routes every job after `changes` through one decision in `ci.yml` (the `route` step of `changes`), and the decision has two outputs:

| Output | Label | Jobs |
|---|---|---|
| `runner` | `autobot-heavy` | every real-work job: shards, short-check, provisioning, frontend, the reusable gates |
| `gate_runner` | `autobot-light` | the summary gates (each job whose steps use `.github/actions/gate-verdict`) |

Both outputs are `ubuntu-latest` on an untrusted run. A summary gate only queues once all its upstream jobs are done. When several landing stacks run at once, the oldest job queued for the heavy pool wins, so a finished stack's gates used to wait behind sibling stacks' shards.

`changes` ("Detect changed paths") runs before that decision, so it picks its own runner (#23723). On a trusted stack (the #22975 conditions) it asks for `autobot-light` while the `live` job counts at least one such runner online (`light_online`), and runs hosted otherwise. Every later job needs it, and a running stack fills the heavy runners, so on the heavy label a second stack's whole run waited for them.

- **Dedicated runners:** each host has 4 small `autobot-light` runners of its own, so up to 8 gates or `changes` jobs run in parallel and each starts in seconds.
- **Fallback:** the heavy runners also carry `autobot-light`, so a gate still runs if the light runner is offline.
- **Same provisioning as the heavy runners:** the light runners share the host tool cache, `jq` and `python3.14`. The gates need all three (`setup-gh`, `setup-python`), and so does `changes`: `gh` (`setup-gh`, through `pr-context`), `jq` (without it the satellite step fails `changes`, and every gate then fails closed), and `setup-python` for its advisory guard report.
- **Full history on a light runner:** `changes` checks out with `fetch-depth: 0`, so a light runner needs the disk and the fetch time of a full clone, inside the job's 10-minute timeout. The gates use sparse checkouts.
- **The second wave still waits (#23723):** `short-check` and `run-precommit`, the jobs that start once `changes` ends, run on `runner`. `live` counts a busy runner as online, so while another stack holds every heavy runner, a second stack's `changes` starts on a light runner but its short-check waits for a heavy one, and nearly every later job needs short-check.
- **The light runner must never carry `autobot-heavy`.** Shard memory budgets assume only heavy runners take shards.
- **Guards:** `repo_tests/ci_sidepiece_every_job_22975_test.py` keeps both routes in step and finds the gate set from the workflow itself. `repo_tests/ci_first_wave_light_runner_23723_test.py` fails when a job that every later job needs (`changes`) asks for `autobot-heavy`; its docstring names what it cannot see, the second wave included.

### Shard overflow (#23081)

The python-suite shards route one by one. The `route` step emits `shard_routes`, which python-shard's matrix attaches through `include`.

- **Pool:** shards 1 to `HEAVY_RUNNER_CAPACITY` of a trusted run. This repository variable (4 on 2026-12-23) caps how many of one run's python shards go to the pool as a whole, not per host and not across runs; the online `autobot-heavy` count caps it too. A host's memory is bounded separately, by the shard lease ([below](#per-host-memory-pool-and-shard-lease-23210)).
- **Hosted:** every later shard runs on GitHub-hosted runners in parallel, so a stack's shards no longer serialise behind each other.
- **A hosted shard:** maps Redis on the fixed port and passes `trusted: false`, so it never publishes the host venv cache.
- **Unset or non-numeric:** every shard of a trusted run stays on the pool.
- **Guard:** `repo_tests/ci_shard_overflow_23081_test.py` runs the route script itself.

### Heavy runner hosts and tiers (#23081, #23210)

There are two self-hosted hosts. Each runs 4 heavy runners (`autobot-heavy` and `autobot-light`) and 4 light runners (`autobot-light` only); the inventory lists them with their labels. Jobs are routed by capability label, never by host.

The `route` step in `ci.yml` splits a trusted run's python shards over two tiers, pool then hosted. `HEAVY_RUNNER_CAPACITY` sets the split: shards 1 to CAPACITY go to `autobot-heavy` (never more than the runners online), later shards go hosted. Unset or non-numeric means every shard goes to the pool.

A workflow that routes to a self-hosted label no inventory runner declares fails `tools/lint/check_runner_watchdog_schedule.py --audit`. Outside a literal `runs-on` and a list or JSON route naming `self-hosted`, the audit knows a label only by its `autobot-` prefix, so a new custom label carries it (a test fails otherwise). The module docstring lists the forms it reads and the ones it does not.

The pool's `provision-packages` entry warms the venv cache of the one host it lands on; a pool shard on the other host builds a new requirements key itself (#23660).

## Stack test selection: `TEST_SELECTION_FULL_EVERY` (#23551)

A stack run selects the python tests its diff can reach (`pipeline-scripts/targeted_tests.py stack`, driven by `scripts/ci/stack_selection.sh`) instead of running the suite; `repo_tests/` always runs. The whole suite runs when the diff touches the root conftest, a testkit, requirements or constraints, pytest config, or a workflow, action or path-filter file under `.github/`, and whenever the selector cannot decide. The repository variable `TEST_SELECTION_FULL_EVERY` (N, default 5 when unset or empty) makes every N-th stack run the whole suite, so a selector miss turns a later stack red. A change under `autobot_shared/` selects the tests that import the changed module (transitively). Whatever the stack changes, it also runs the whole suite when the selection exceeds `TEST_SELECTION_MAX_CLOSURE` test files (default 1000), when the change reaches the root conftest through imports (any conftest, if it touches `autobot_shared/`), or when the selector fails, for example because the import graph cannot be built. The stack's number is the optional `stack_ordinal` workflow input, passed by the dispatcher (stack-land) and counted per stack; without it the run falls back to `github.run_number`, which counts every `ci.yml` run, so the safety net then fires on the wrong cadence. A re-run of a workflow run keeps its `run_number` (and its dispatch inputs), so it repeats the same full or selected choice. A diff that selects no test and is not only documentation (`docs/`, `*.md`) or frontend code runs the whole suite, as does a selection with no test under a directory the job collects. An SLM shard with no selected tests ends as an empty shard (notice, exit 0).

## Per-host memory pool and shard lease (#23210)

Every shard leases memory from a host-wide pool (`scripts/ci/mem_lease.sh`). The repository variables `CI_MEM_POOL_MB` and `CI_MEM_LEASE_SHARD_MB` are the same on every host, so a host with more RAM overrides them locally, and its shards get more xdist workers (workers = (lease - reserve) / worker size).

Precedence, highest first; a malformed value (non-digits, 0, empty) is skipped with a `::warning::` naming its source:

1. `host.conf` in the pool dir: `$HOME/.ci-mem-pool/host.conf` of the runner user (or `$CI_MEM_POOL_DIR/host.conf`). Plain `KEY=VALUE` lines for `CI_MEM_POOL_MB` and the lease keys `CI_MEM_LEASE_*_MB`; read, never sourced; other keys, blank lines and `#` comments are ignored.
2. Runner-service environment `CI_HOST_MEM_POOL_MB` and `CI_HOST_MEM_LEASE_<NAME>_MB` (the lease key without its `CI_` prefix, e.g. `CI_HOST_MEM_LEASE_SHARD_MB`; distinct names: the workflow's job-level `CI_MEM_POOL_MB` would shadow a same-named variable).
3. The workflow value (repository variable or default).

Each lease key is per job: `CI_MEM_LEASE_SHARD_MB` (python shards, what drives the xdist workers) never changes the frontend (`CI_MEM_LEASE_FRONTEND_MB`) or CodeQL (`CI_MEM_LEASE_CODEQL_MB`) lease. The generator writes only the pool and the shard lease; add the other `CI_MEM_LEASE_*_MB` keys by hand if a host needs them. The ledger lives in the runner user's `$HOME`, so runners on one host must share one user and `$HOME` for admission to be host-wide; that one `host.conf` then serves all of them.

**Install it** (once per host, as the runner user, from a checkout of this repository). The generator prints by default and never runs in CI:

```bash
scripts/ci/mem_pool_host_conf.sh --unit <runner service unit> --workers 2          # review the two keys
scripts/ci/mem_pool_host_conf.sh --unit <runner service unit> --workers 2 --write  # write host.conf atomically
```

This is not a step of `scripts/provision-runner-host.sh`: `host.conf` lives in each runner user's `$HOME`, so it is run as that user and not as root, and it is not an apt or package step.

The rule: pool = the unit's `MemoryMax` (capped at `MemTotal`), or `MemTotal` minus `CI_MEMORY_RESERVE_MB` without `--unit` or with no finite limit; lease = N x `PYTEST_WORKER_MB` + `CI_MEMORY_RESERVE_MB`, N clamped to what the pool holds. Both numbers are read from `ci.yml`. It fails and writes nothing on malformed input or a `--unit` that systemd does not report as loaded (a typo never falls back to the whole RAM); stderr says which pool branch it took. In `mem_lease.sh` a malformed workflow value is an error, not a fallback. Re-run it after a RAM or `MemoryMax` change.

**Verify** it: the next job's `Lease memory on the shared host` step prints `memory lease of <MB> MB (host.conf) acquired from a pool of <MB> MB (host.conf)`; `workflow` there means the file was not read, and `host-env` means the `CI_HOST_*` variables won. The guards are `scripts/ci/mem_lease_test.py`, `scripts/ci/mem_peak_test.py` and `scripts/ci/mem_pool_host_conf_23210_test.py`.

**Is the lease the right size?** The job's `Release the memory lease` step prints `highest sampled memory use <MB> MB of the <MB> MB leased` (`scripts/ci/mem_peak.sh`, #23051): memory the kernel cannot drop, read every `CI_MEM_PEAK_POLL_S` seconds. A shorter spike can be higher, and service containers are not counted, so leave room above it. CodeQL sizes itself from its lease, so its figure is what it used with that lease, not the least it can work with.

## Pre-stack check of one pull request (`pr-precheck.yml`, #23083)

A pull request's own tests used to run first inside a landing stack, where one PR's defect cost every other PR in the stack a 30 to 60 minute run. `pr-precheck.yml` runs the fast guards and only the tests the PR touches, side by side, in about ten minutes, before it joins a stack.

* **Fast guards (#18499).** The `fast-guards` job runs the guards of `ci.yml`'s `short-check` on the merge with main, by the same script (`scripts/ci/pytest_guard_list.sh`) and list (`tools/git-hooks/fast_guard_tests.txt`), then the two checks of the hardcoded-value baseline. **The artifact's verdict is `pass` only when both jobs are green** (see Result). It is not a landing gate: the stack still runs everything. The workflow is read from the pull request's own branch, so a branch cut before this job existed has to merge main first.
* **Hosted only.** Its four jobs are `runs-on: ubuntu-latest` and never the self-hosted pool, so it runs beside a landing stack instead of queueing behind it. `repo_tests/pr_precheck_workflow_23083_test.py` pins that, the 35 minute job bound (every step carries its own `timeout-minutes`, and their sum plus 1 minute of margin must fit inside it; a usual run takes about ten), and that pytest and vitest only ever receive the selected files.
* **Dispatch.** `workflow_dispatch` with `pr_number` and `head_sha`. The `control` job, the only one with `actions: write` and one that runs no pull-request code, has `pr-context` validate the head as for `ci.yml`: a run whose commit or live head differs from `head_sha` is cancelled, and a fork head runs only from the coordinator's `ci/pr-<N>` mirror after owner approval. The jobs that run the pull request's code (all after `control`) hold read scopes only. No secrets. No pull-request event starts it (`repo_tests/pr_workflows_are_dispatch_only_test.py`), so each new head needs its own dispatch: `gh workflow run pr-precheck.yml --ref <head branch> -f pr_number=<N> -f head_sha=<head commit>`.
* **Merged onto main.** After `pr-context`, `scripts/ci/checkout_pr_merge.sh` fetches GitHub's `refs/pull/<N>/merge`, retries while the ref is stale, refuses a merge whose second parent is not `head_sha` or whose first parent is not the `origin/main` fetched with it (a merge built on an outdated main), a moved head or a base that is not `main` (the pins are read together with `mergeable` and checked before `false` is read as a conflict), and one whose pull request's base (the API's `base.ref`, never commit ancestry: this repository squash-merges, #15036) is not `main`, and tests that merge commit; the changed files are `pr-merge^1...pr-merge^2`. A PR that does not merge (`mergeable == false` or no merge ref) gets the verdict `conflict` and fails; a stale ref is refused (`merge: stale`), and no usable ref although `mergeable` was not `false` is `infra` (`merge: ref unavailable`), both verdict `fail`. New lookup attempts stop after `MERGE_LOOKUP_BUDGET_S`, every network call in it is wrapped in `timeout -k` (`MERGE_CALL_TIMEOUT_S`), and the step has its own 3 minute timeout. `main` is fetched with the explicit refspec `+refs/heads/main:refs/remotes/origin/main`.
* **One selection.** `pipeline-scripts/targeted_tests.py` (`select`): the PR's changed test files; the siblings `<name>_test.py` / `test_<name>.py` of changed sources, beside them and under a `tests/` beside them; every test file that imports a changed source module (`import <mod>`, `from <mod> import`, `from <pkg> import <name>`, the dotted name resolved against `pytest.ini` `pythonpath`; never truncated); the guard test rows (`GUARD_TESTS`, the same rows as stack-land's `--precheck-targeted`); and, per frontend package, `vitest related` on the changed files (a `libs/autobot-ui` change selects both packages; a `vite.config.*` / `vitest.config.*` file is never a target, because vitest's default `forceRerunTriggers` would run every spec on it, so a config-only change is `nothing-to-check`). A vitest run that executes no test (exit 0 with an empty report, or no report) is a no-op, never a pass; an unreadable (truncated) report is a red step beside the exit code. Test files that import a changed module relatively (`from .x import y`) are resolved from their own package, and a changed package `__init__.py` also selects the importers of its child modules. Git path lists are read NUL-delimited and the selection lists are handed to the runner NUL-delimited. ffmpeg and tesseract are provisioned by the shared `setup-python-suite` install step whenever backend tests are selected. An empty selection is the verdict `nothing-to-check`: **not a pass**. The job is green but the PR is unchecked, the artifact never says `pass` for it, and a consumer must treat it as unchecked. The same holds for `too-broad`: a pytest part with more than `PR_PRECHECK_MAX_TESTS` (default 150; `PR_PRECHECK_MAX_SLM_TESTS`, default 40, for the SLM session) test files, typically from a hub module, does not run; the count and cap are in the artifact's `selected.too_broad`, and the frontend selection still runs. A run where every selected test was deselected by `-m` and no other step ran is also `nothing-to-check`. A malformed cap variable fails `select` naming it. The artifact's `steps` maps each run step to its exit code. SLM backend tests match only SLM and shared module names, other tests only backend and shared ones (the two backends reuse `api`/`services`). Each test step has its own env-backed budget (backend pytest 340 s, SLM pytest 120 s, vitest 130 s per package, the packages in sequence), enforced by `timeout -k` (`KILL_GRACE_S`, 10 s, so a process that ignores TERM is killed), and a step `timeout-minutes` of that plus the grace and one minute; a slow run ends with an exit code (124, or 137 after a forced kill) the verdict sees; a missing selection or a failed selection step fails the verdict. Every selected step must report an exit code (a missing one is `<step>: did not run`, verdict `fail`), a failed setup step fails the verdict, and pytest exit 5 is tolerated only when pytest printed "no tests ran" (recorded in the artifact's `notes`). The job carries the same hosted Redis service container as ci.yml's python shards.
* **Result.** Every run that gets past the `control` job uploads the artifact with a verdict that is not `pass` on any failure (an unreadable GitHub or a timed-out lookup is `fail`, merge state `infra`). The last job, `result`, writes it (`pipeline-scripts/precheck_result.py`) from the tests job's own document (artifact `pr-precheck-tests`, not a verdict) and the result of `control`, `pr-precheck` and `fast-guards`: a job that failed, was cancelled, timed out or was skipped (none is skipped on purpose), or a missing tests document, makes the verdict `fail` (`conflict` stays `conflict`); every step of the job has its own `timeout-minutes`, which sum to 33 minutes inside the job's 35 (a usual run takes about ten), so a job-level cancel never pre-empts the tests' verdict step. **A consumer must treat a missing artifact as not-pass**: only a run cancelled or killed outside those bounds leaves none. The artifact `pr-precheck-result` holds `{pr, head_sha, selected, failed, verdict, notes, steps, jobs}` (`verdict` is `pass`, `fail`, `conflict`, `nothing-to-check` or `too-broad`); the run is red on `fail` and `conflict`. dev-skills stack-land reads it (dev-skills #178).

## Verifying

After provisioning, confirm a job actually landed on a runner rather than falling back:

```bash
gh api repos/:owner/:repo/actions/jobs/<job-id> --jq '.runner_name'
```

A green check alone does not prove it ran self-hosted.
