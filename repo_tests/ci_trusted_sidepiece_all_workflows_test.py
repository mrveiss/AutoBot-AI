# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every job of every workflow runs on the sidepiece pool when the run is OURS, else hosted (#22910).

Owner rule: run our pull requests and our automation on sidepiece (the self-hosted pool, switched on by the repo
variable ``HEAVY_RUNNER == 'on'``), and anything not made by us on GitHub-hosted runners. ci.yml decides this once in
its ``route`` step and hands the answer to its jobs and reusable workflows (``fromJSON(inputs.runner)``). Every OTHER
workflow carries the one expression ``_RUNS_ON`` below, byte for byte, so there is one definition and no per-file
variant:

* a ``pull_request`` is ours only when its AUTHOR is the repository owner AND its head repo is this repo (a Dependabot
  or any bot or external author on a same-repo branch is not ours; a fork is not);
* a ``push``, ``workflow_dispatch``, ``schedule``, ``merge_group`` or ``release`` is ours when its actor is
  not a bot (only maintainers can start them). ``workflow_run`` is NOT: it can be triggered by a fork pull request
  and runs with the base repository's trust, so it stays hosted;
* ``pull_request_target`` and every other event (``issues``, comments) is never ours.

A job on a literal hosted runner must sit in ``_HOSTED_ONLY`` with a reason from ``_REASONS``.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml
from repo_tests._ci_shards import one_line
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOT = repo_root()
# Literal full-path globs below on purpose: the glob sweep records a read it can see (#22948).
_WORKFLOWS = _ROOT / ".github" / "workflows"


def _action_files(root: Path) -> list[Path]:
    """Every tracked composite ``action.yml``, from the index: worktrees live inside the working copy (#15955)."""
    try:
        tracked = tracked_paths(root, ".github/actions")
    except EmptyEnumeration:
        # An empty repository is what `reach_declarations_test` hands every declaration: it needs an empty RESULT,
        # and the declaration's floor then raises the typed ReachFloorError (see excluded_tree_size_debt_test).
        return []
    return sorted(root / n for n in tracked if n.endswith("/action.yml"))


_RUNS_ON = (
    "${{ vars.HEAVY_RUNNER == 'on' && ((github.event_name == 'pull_request' && "
    "github.event.pull_request.user.login == github.repository_owner && "
    "github.event.pull_request.head.repo.full_name == github.repository) || "
    '(contains(fromJSON(\'["push","workflow_dispatch","schedule","merge_group","release"]\'), '
    "github.event_name) && !endsWith(github.actor, '[bot]'))) && "
    "fromJSON('[\"self-hosted\",\"autobot-heavy\"]') || 'ubuntu-latest' }}"
)
# #23247: the same trust guard, light-pool label. Every heavy runner also carries `autobot-light`, so a light job can
# still land anywhere, but the light-only runners are idle while stack CI saturates the heavy pool.
_RUNS_ON_LIGHT = _RUNS_ON.replace("autobot-heavy", "autobot-light")
# Trivial gates (sparse checkout, `gh` calls, a short script) that pr-coordinator dispatches. Only pr-blocking-findings
# is waited on synchronously (stack-land runs `pr-coordinator --findings-gate`); the rest are cheap and ride along.
# Test and build jobs never belong here: they take a heavy slot on purpose.
_LIGHT_WORKFLOWS = {
    "pr-blocking-findings.yml",
    "pr-template-check.yml",
    "pr-issue-validation.yml",
    "pr-structure.yml",
    "no-commit-trailers.yml",
}
_CALLED = "${{ fromJSON(inputs.runner) }}"  # a reusable workflow ci.yml calls: the gated runner arrives as an input
_POOL = ["self-hosted", "autobot-heavy"]
_REASONS = {
    "fork-untrusted": "a fork pull request never reaches the host (the expression itself; no literal needed)",
    "pull_request_target": "runs with secrets against fork-controlled refs (the expression itself)",
    "runner-health": "reports or repairs the pool itself: it must not queue behind the outage it detects",
    "shared-host": "fixed host ports, fixed compose names or host-wide sudo: two runners on one host collide",
    "actions-cache": "saves the hosted-only GitHub Actions caches from main; a self-hosted runner has none (#23497)",
    "release-commit": "commits on `release`, which the hook in a self-hosted workspace refuses; an installer that is "
    "published is built on a machine without leftovers of other jobs (#24167)",
    "hosted-precheck": "the pre-stack check of one pull request must run beside a landing stack, not queue behind it (#23083)",
}
_HOSTED_ONLY = {
    "self-hosted-runner-health.yml": "runner-health",
    "ci-dispatch-watchdog.yml": "runner-health",
    "sync-branches-with-main.yml": "runner-health",
    "_gate-docker-smoke.yml": "shared-host",
    "_gate-migration.yml": "shared-host",
    "co-located-smoke.yml": "shared-host",
    "hardened-smoke-test.yml": "shared-host",
    "clean-install.yml": "shared-host",
    "company-os-workflow-e2e.yml": "shared-host",
    "test-durations.yml": "shared-host",
    "coverage.yml": "shared-host",
    "marker-tests.yml": "shared-host",
    "scheduled-cold-cache-canary.yml": "shared-host",
    "slm-postgres-copy.yml": "shared-host",
    "pr-precheck.yml": "hosted-precheck",
    "cache-warm.yml": "actions-cache",
    "release.yml": "release-commit",
}
# Jobs inside a pool-routed workflow that run hosted on purpose: (workflow, job) -> reason. The one list: the
# per-job routing test in ci_sidepiece_every_job_22975_test imports it rather than keeping its own (#22975).
_HOSTED_JOBS = {
    (
        "_gate-code-quality.yml",
        "codeql-ceiling",
    ): "only polls the API for the serial CodeQL legs; on the pool it would idle one runner for hours",
    (
        "_gate-frontend-test.yml",
        "rendered-contrast",
    ): "installs a browser's system libraries with sudo; the pool's runner user has no general sudo (#21745)",
    (
        "scheduled-nightly-suite.yml",
        "report",
    ): "opens the issue the next stack is to wait on; queued on an offline pool it would never be written (#23643)",
}


def _doc(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _files() -> list[Path]:
    return sorted(p for p in _ROOT.glob(".github/workflows/*.yml") if p.name != "ci.yml")


# Every workflow but ci.yml (82 measured 2026-12-14, #22975; pinned by design, #23154): an empty glob would
# parametrise nothing and pass.
WORKFLOW_REACH = declare(
    "ci-trusted-sidepiece-all-workflows",
    discover=lambda root: sorted(p for p in root.glob(".github/workflows/*.yml") if p.name != "ci.yml"),
    what="workflow files (all but ci.yml) checked for the shared trust expression",
    roots=(".github/workflows",),
    floor=80,  # mid-window: population 81; lowered: #23575 removed the AI security review workflow (owner, #23154)
    growth=10,
)


def _runs_on(job: dict) -> str:
    return one_line(job["runs-on"]) if "runs-on" in job else ""


@pytest.mark.parametrize("path", _files(), ids=lambda p: p.name)
def test_every_job_routes_through_the_shared_expression_or_is_listed_hosted(path: Path) -> None:
    for name, job in _doc(path)["jobs"].items():
        if "uses" in job:
            continue
        runs_on = _runs_on(job)
        if (path.name, name) in _HOSTED_JOBS:
            assert runs_on in {"ubuntu-latest", "ubuntu-24.04"}, f"{path.name}:{name} is hosted on purpose, not literal"
        elif path.name in _HOSTED_ONLY:
            assert runs_on in {"ubuntu-latest", "ubuntu-24.04"}, f"{path.name}:{name} is hosted-only but says otherwise"
        elif path.name in _LIGHT_WORKFLOWS:
            assert runs_on == one_line(_RUNS_ON_LIGHT), f"{path.name}:{name} is not the light trust expression"
        else:
            assert runs_on in {one_line(_RUNS_ON), _CALLED}, f"{path.name}:{name} is not the shared trust expression"


def test_hosted_only_list_is_current_and_every_reason_is_declared() -> None:
    names = {p.name for p in _files()}
    assert set(_HOSTED_ONLY) <= names, f"stale entries: {sorted(set(_HOSTED_ONLY) - names)}"
    assert set(_HOSTED_ONLY.values()) <= set(_REASONS)
    for fname in _HOSTED_ONLY:
        literal = [_runs_on(j) for j in _doc(_WORKFLOWS / fname)["jobs"].values() if "uses" not in j]
        assert literal and all(r in {"ubuntu-latest", "ubuntu-24.04"} for r in literal), f"{fname}: not literal hosted"


def test_light_workflow_list_is_current_and_disjoint_from_hosted_only() -> None:
    assert _LIGHT_WORKFLOWS <= {p.name for p in _files()}, "stale light entries"
    assert not _LIGHT_WORKFLOWS & set(_HOSTED_ONLY), "a workflow is either hosted-only or light"


def test_no_workflow_has_a_pull_request_target_job_on_the_pool() -> None:
    for path in _files():
        triggers = _doc(path).get("on") or _doc(path).get(True) or {}
        events = (
            triggers
            if isinstance(triggers, dict)
            else {t: None for t in ([triggers] if isinstance(triggers, str) else triggers)}
        )
        if "pull_request_target" in events:
            assert path.name in _HOSTED_ONLY, f"{path.name}: pull_request_target must stay hosted"


def _truthy_pool(ctx: dict[str, str]) -> bool:
    """Evaluate ``_RUNS_ON`` over one context; True when it selects the pool."""
    body = _RUNS_ON.removeprefix("${{").removesuffix("}}")
    py = body.replace("&&", " and ").replace("||", " or ")
    py = re.sub(r"!(?!=)", " not ", py)
    py = re.sub(r"\b((?:github|vars)\.[A-Za-z_.]+)", lambda m: f"C[{m.group(1)!r}]", py)
    env = {
        "C": {k: ctx.get(k, "") for k in set(re.findall(r"C\['([^']+)'\]", py)) | set(ctx)},
        "fromJSON": json.loads,
        "contains": lambda hay, needle: needle in hay,
        "endsWith": lambda s, suffix: str(s).endswith(suffix),
        "__builtins__": {},
    }
    return eval(py, env) == _POOL  # noqa: S307 - this repo's own workflow expression, no builtins


def _ctx(event: str, actor: str = "mrveiss", var: str = "on", author: str = "", head: str = "") -> dict[str, str]:
    return {
        "vars.HEAVY_RUNNER": var,
        "github.event_name": event,
        "github.actor": actor,
        "github.repository": "o/r",
        "github.repository_owner": "mrveiss",
        "github.event.pull_request.user.login": author,
        "github.event.pull_request.head.repo.full_name": head,
    }


@pytest.mark.parametrize(
    ("label", "ctx", "pool"),
    [
        ("owner pull request, same repo", _ctx("pull_request", author="mrveiss", head="o/r"), True),
        (
            "dependabot pull request, same repo",
            _ctx("pull_request", "dependabot[bot]", author="dependabot[bot]", head="o/r"),
            False,
        ),
        ("fork pull request by the owner's namesake", _ctx("pull_request", author="mrveiss", head="x/r"), False),
        ("external author, same repo branch", _ctx("pull_request", author="someone", head="o/r"), False),
        ("pull_request_target", _ctx("pull_request_target", author="mrveiss", head="o/r"), False),
        ("stack dispatch by the owner", _ctx("workflow_dispatch"), True),
        ("dispatch by a bot", _ctx("workflow_dispatch", "dependabot[bot]"), False),
        ("push by the owner", _ctx("push"), True),
        ("push by the actions bot", _ctx("push", "github-actions[bot]"), False),
        ("schedule", _ctx("schedule"), True),
        ("merge_group", _ctx("merge_group"), True),
        ("workflow_run triggered by a fork pull request", _ctx("workflow_run"), False),
        ("release published by the owner", _ctx("release"), True),
        ("release published by a bot", _ctx("release", "github-actions[bot]"), False),
        ("issues event", _ctx("issues", "anyone"), False),
        ("owner pull request, switch off", _ctx("pull_request", var="off", author="mrveiss", head="o/r"), False),
        ("dispatch, switch off", _ctx("workflow_dispatch", var=""), False),
    ],
)
def test_expression_semantics(label: str, ctx: dict[str, str], pool: bool) -> None:
    assert _truthy_pool(ctx) is pool, label


def test_sparse_checkouts_that_take_actions_also_take_the_setup_gh_scripts() -> None:
    """setup-gh sources scripts/ci/host_venv_cache.sh from the workspace: a sparse clone without it fails on the pool."""
    for path in _files():
        for line in path.read_text(encoding="utf-8").splitlines():
            if 'sparse-checkout: ".github/actions\\n' in line:
                assert "scripts/ci" in line, f"{path.name}: sparse checkout lacks scripts/ci for setup-gh"


_GUARD = _ROOT / "scripts" / "ci" / "bot_branch_guard.sh"


@pytest.mark.parametrize("fname", ["repin-reach-floors.yml", "repin-size-ceilings.yml"])
def test_the_repin_bots_guard_the_force_push(fname: str) -> None:
    text = (_WORKFLOWS / fname).read_text(encoding="utf-8")
    guard, push = text.index("scripts/ci/bot_branch_guard.sh"), text.index("git push --force-with-lease")
    assert guard < push, f"{fname}: the guard must run before the force-push"
    assert 'if [ "$guard" = 3 ]; then exit 0; fi' in text, f"{fname}: a hand-edited branch must skip the push"
    assert '[ "$guard" = 0 ] || exit "$guard"' in text, f"{fname}: a failed lookup must fail closed"


def _run_guard(tmp_path: Path, authors: str, head: str = "abc", ok: bool = True) -> int:
    gh = tmp_path / "gh"
    gh.write_text(
        f"#!/usr/bin/env bash\n{'cat <<EOF' if ok else 'echo boom >&2; exit 1; cat <<EOF'}\n{authors}\nEOF\n",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "GITHUB_REPOSITORY": "o/r",
        "GH_RETRY_ATTEMPTS": "1",
    }
    env.pop("GITHUB_STEP_SUMMARY", None)
    cmd = ["bash", str(_GUARD), "automation/x", "bot@x", head, "github-actions[bot]"]
    return subprocess.run(cmd, env=env, capture_output=True, text=True, check=False).returncode  # noqa: S603


_BOT = "bot@x github-actions[bot]"


@pytest.mark.parametrize(
    ("authors", "head", "ok", "code"),
    [
        (f"total 2\naaaaaaaaaa {_BOT}\nbbbbbbbbbb {_BOT}", "abc", True, 0),  # only bot commits: overwrite
        (f"total 2\naaaaaaaaaa {_BOT}\ncccccccccc human@x someone", "abc", True, 3),  # a hand commit: never overwrite
        (f"total 1\naaaaaaaaaa {_BOT.split()[0]} spoofer", "abc", True, 3),  # the bot's email on another account
        (f"total 300\naaaaaaaaaa {_BOT}", "abc", True, 4),  # the listing is capped: unseen commits fail closed
        ("", "", True, 0),  # no remote branch
        ("", "abc", False, 1),  # lookup failed: fail closed, neither 0 nor 3
    ],
)
def test_guard_exit_codes(tmp_path: Path, authors: str, head: str, ok: bool, code: int) -> None:
    assert _run_guard(tmp_path, authors, head, ok) == code


def test_guard_names_the_pr_once() -> None:
    text = _GUARD.read_text(encoding="utf-8")
    assert "${pr:+#${pr}}${pr:-none}" not in text, "that prints #1212 for PR 12"
    assert 'pr_ref="${pr:+#${pr}}"' in text and "${pr_ref:-none}" in text


def _sparse_files() -> list[Path]:
    return sorted([*_ROOT.glob(".github/workflows/*.yml"), *_action_files(_ROOT)])


# Every workflow and composite action that may carry a sparse checkout (#22975): an empty glob would pass vacuously.
SPARSE_REACH = declare(
    "ci-sparse-checkout-cone-mode",
    discover=lambda root: sorted([*root.glob(".github/workflows/*.yml"), *_action_files(root)]),
    what="workflows and composite actions checked for cone-compatible sparse checkouts",
    roots=(".github/workflows", ".github/actions"),
    floor=98,  # mid-window: population 99; kept: never lowered (owner, #23154)
    growth=10,
)


def _sparse_steps(path: Path) -> list[dict]:
    doc = _doc(path)
    jobs = (doc.get("jobs") or {}).values()
    steps = [s for j in jobs for s in (j.get("steps") or [])]
    steps += (doc.get("runs") or {}).get("steps") or []
    return [s for s in steps if isinstance(s, dict) and "sparse-checkout" in (s.get("with") or {})]


@pytest.mark.parametrize("path", _sparse_files(), ids=lambda p: p.relative_to(_ROOT).as_posix())
def test_sparse_checkout_stays_in_cone_mode(path: Path) -> None:
    for step in _sparse_steps(path):
        opts = step["with"]
        assert str(opts.get("sparse-checkout-cone-mode", "true")).lower() != "false", (
            f"{path.name}: non-cone sparse-checkout leaves core.sparseCheckout=true in a reused self-hosted "
            "workspace and hides files from every later job (#22975)"
        )
        for entry in (e.strip() for e in str(opts["sparse-checkout"]).splitlines() if e.strip()):
            name = entry.rstrip("/").rsplit("/", 1)[-1]
            assert not re.search(r"\.[A-Za-z0-9]+$", name) and not name.startswith(
                "."
            ), f"{path.name}: sparse-checkout entry {entry!r} is a file; cone mode takes directories only"


def _cache_files() -> list[Path]:
    return sorted([*_ROOT.glob(".github/workflows/*.yml"), *_action_files(_ROOT)])


def _setup_cache_steps(path: Path) -> list[dict]:
    """Steps of one workflow or composite that give actions/setup-node or setup-python a non-empty ``cache:``."""
    doc = _doc(path)
    jobs = (doc.get("jobs") or {}).values()
    if path.name != "action.yml" and not any(
        "HEAVY_RUNNER" in str(j.get("runs-on")) or "inputs.runner" in str(j.get("runs-on")) for j in jobs
    ):
        return []  # no job of this workflow can reach the pool
    steps = [s for j in jobs for s in (j.get("steps") or [])]
    steps += (doc.get("runs") or {}).get("steps") or []
    found = []
    for step in steps:
        uses = str(step.get("uses", "")) if isinstance(step, dict) else ""
        if re.match(r"actions/setup-(node|python)@", uses) and str((step.get("with") or {}).get("cache", "")).strip():
            found.append(step)
    return found


# Workflows and composites whose setup-node / setup-python steps carry a built-in cache and can run on the pool
# (#22975): an empty discovery would parametrise nothing and pass.
SETUP_CACHE_REACH = declare(
    "ci-pool-setup-action-builtin-cache",
    discover=lambda root: [
        p for p in sorted([*root.glob(".github/workflows/*.yml"), *_action_files(root)]) if _setup_cache_steps(p)
    ],
    what="workflows and composites with a setup-node or setup-python built-in cache that a pool job can run",
    roots=(".github/workflows", ".github/actions"),
    floor=14,  # mid-window: population 15; kept: never lowered (owner, #23154)
    growth=10,
)


@pytest.mark.parametrize(
    "path", [p for p in _cache_files() if _setup_cache_steps(p)], ids=lambda p: p.relative_to(_ROOT).as_posix()
)
def test_pool_jobs_do_not_upload_the_setup_action_cache_to_github(path: Path) -> None:
    for step in _setup_cache_steps(path):
        cache = str(step["with"]["cache"])
        assert "runner.environment" in cache, (
            f"{path.name}: setup-node/setup-python `cache: {cache}` uploads to the GitHub cache service in its post "
            "step; the pool's uplink stalls at about 0.2 MB/s and the job is killed by its timeout. Use "
            "`${{ runner.environment != 'self-hosted' && '<npm|pip>' || '' }}` (#22975)"
        )
