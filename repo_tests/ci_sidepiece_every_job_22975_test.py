# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every ci.yml job reaches the self-hosted runners only through the one trust gate (#22975).

``changes.outputs.runner`` (decided once, by the ``route`` step) is the one definition of "trusted and pooled". A job
either routes through it (directly as ``fromJSON(needs.changes.outputs.runner)``, or by passing it as the ``runner``
input of a reusable workflow) or is listed here as hosted-only with a reason. There is no slot count and no per-job
expression: a trusted stack run queues ALL its jobs on the pool (owner rule 2026-12-09).
Fork code never reaches the host: no job can select ``self-hosted`` without that output (or, for ``changes`` itself,
its event clause plus a refusal of every ``ci/pr-*`` ref).
"""

from __future__ import annotations

import pytest
import yaml
from repo_tests._ci_shards import ci_document, one_line
from repo_tests._paths import repo_root
from repo_tests._reach import declare
from repo_tests.ci_python_shard_heavy_runner_test import evaluate

_WORKFLOWS = repo_root() / ".github" / "workflows"
WORKFLOW_REACH = declare(
    "ci-sidepiece-every-job-workflows",
    discover=lambda root: sorted(root.glob(".github/workflows/*.yml")),
    what="workflow files checked for a self-hosted runner reached outside the trust gate",
    roots=(".github/workflows",),
    floor=81,  # mid-window: population 82; lowered: #23575 removed the AI security review workflow (owner, #23154)
    growth=10,
)
_RUNS_ON = "${{ fromJSON(needs.changes.outputs.runner) }}"
_RUNNER_INPUT = "${{ needs.changes.outputs.runner }}"
# #23074: a summary gate (a job whose steps use the gate-verdict action) routes through `gate_runner`, the same
# decision on the `autobot-light` label, so it never queues behind a sibling stack's shards on the heavy pool.
_GATE_RUNS_ON = "${{ fromJSON(needs.changes.outputs.gate_runner) }}"

# ci.yml direct jobs that stay on GitHub-hosted runners, and why. None: release-eligible moved to its own workflow.
_HOSTED_DIRECT: dict[str, str] = {
    "live": "#22945: the runner-liveness query cannot run on the pool it decides about",
}

# ci.yml `uses:` jobs that stay on GitHub-hosted runners, and why.
_HOSTED_CALLS = {
    "run-docker-smoke": "docker compose, fixed network names, shared docker daemon: two runners on one host collide",
    "run-migration-gate": "service container on fixed host port 5432: concurrent jobs on one host collide",
}
# Reusable workflows whose jobs keep a literal runner, and why (same reasons as the callers above).
_HOSTED_FILES = {"_gate-docker-smoke.yml", "_gate-migration.yml"}


def _shared_runs_on() -> str:
    from repo_tests.ci_trusted_sidepiece_all_workflows_test import _RUNS_ON

    return _RUNS_ON


def _hosted_jobs() -> dict:
    """The one list of jobs hosted on purpose inside a pool-routed workflow (owned by the all-workflows test)."""
    from repo_tests.ci_trusted_sidepiece_all_workflows_test import _HOSTED_JOBS

    return _HOSTED_JOBS


_SHARED_RUNS_ON = _shared_runs_on()
_HOSTED_JOBS = _hosted_jobs()


def _jobs() -> dict:
    return ci_document()["jobs"]


def _load(name: str) -> dict:
    return yaml.safe_load((_WORKFLOWS / name).read_text(encoding="utf-8"))


def _called_files() -> set[str]:
    return {j["uses"].rsplit("/", 1)[-1] for j in _jobs().values() if "uses" in j}


def test_every_direct_job_routes_through_the_canonical_gate() -> None:
    for name, job in _jobs().items():
        if "uses" in job or name == "changes":
            continue
        if name in _HOSTED_DIRECT:
            assert one_line(job["runs-on"]) == "ubuntu-latest", f"{name} is hosted-only but says otherwise"
            continue
        if name in ("python-shard", "provision-packages"):  # #23081: per-entry routes, shard_/provision_routes
            assert one_line(job["runs-on"]) == "${{ matrix.runner }}", f"{name} routes only through its matrix entry"
            continue
        want = _GATE_RUNS_ON if _is_summary_gate(job) else _RUNS_ON
        assert one_line(job["runs-on"]) == want, f"{name}: runs-on is not the one routing expression for its kind"
        assert "changes" in job["needs"], f"{name}: the gate reads needs.changes"


def _is_summary_gate(job: dict) -> bool:
    return any(str(step.get("uses", "")).endswith("/gate-verdict") for step in job.get("steps", []))


def test_summary_gates_are_found_and_gate_runner_is_hosted_exactly_when_runner_is() -> None:
    """#23074: the gate set is read from the workflow, never listed by hand; a zero would make the rule vacuous."""
    gates = [name for name, job in _jobs().items() if "uses" not in job and _is_summary_gate(job)]
    assert len(gates) >= 9, f"only {gates} use gate-verdict: the detector stopped reaching the gates"
    assert _jobs()["changes"]["outputs"]["gate_runner"] == "${{ steps.route.outputs.gate_runner }}"
    route = next(st for st in _jobs()["changes"]["steps"] if st.get("id") == "route")["run"]
    lines = [line.strip() for line in route.splitlines()]
    # #22945: each is hosted unless the trust gate AND an online runner of its label say otherwise; the value
    # is executed per case in ci_shard_overflow_23081_test.py (test_the_run_wide_runners_follow_the_online_runners).
    pooled = (
        ("runner", "POOL_ONLINE", '["self-hosted","autobot-heavy"]'),
        ("gate_runner", "LIGHT_ONLINE", '["self-hosted","autobot-light"]'),
    )
    for key, online, value in pooled:
        assert f"{key}='\"ubuntu-latest\"'" in lines, f"{key} does not default to hosted"
        want = f'if [ "${{HEAVY}}" = "true" ] && [ "${{{online}}}" -gt 0 ]; then {key}=\'{value}\'; fi'
        assert want in lines, f"{key} is not pooled on the trusted, online branch"
        assert f'echo "{key}=${{{key}}}" >> "$GITHUB_OUTPUT"' in lines


def test_every_called_workflow_gets_the_runner_or_is_listed_hosted() -> None:
    for name, job in _jobs().items():
        if "uses" not in job:
            continue
        runner = one_line((job.get("with") or {}).get("runner", ""))
        if name in _HOSTED_CALLS:
            assert runner == "", f"{name} is hosted-only ({_HOSTED_CALLS[name]}) but passes a runner"
        else:
            assert runner == _RUNNER_INPUT, f"{name}: non-canonical runner"
            assert "changes" in job["needs"]


def test_hosted_allowlist_matches_the_workflow() -> None:
    uses = {n for n, j in _jobs().items() if "uses" in j}
    assert set(_HOSTED_CALLS) <= uses, "stale hosted-only entry"
    hosted_files = {_jobs()[n]["uses"].rsplit("/", 1)[-1] for n in _HOSTED_CALLS}
    assert hosted_files == _HOSTED_FILES


@pytest.mark.parametrize("fname", sorted(_called_files()))
def test_called_workflow_runs_on_the_input_or_is_hosted(fname: str) -> None:
    doc = _load(fname)
    call = (doc.get("on") or doc.get(True))["workflow_call"]
    for job_name, job in doc["jobs"].items():
        runs_on = one_line(job.get("runs-on", ""))
        if (fname, job_name) in _HOSTED_JOBS:
            assert runs_on == "ubuntu-latest", f"{fname}:{job_name} is hosted on purpose and must say so literally"
        elif fname in _HOSTED_FILES:
            assert runs_on == "ubuntu-latest", f"{fname}:{job_name} is hosted-only and must say so literally"
        else:
            assert runs_on == "${{ fromJSON(inputs.runner) }}", f"{fname}:{job_name} ignores the runner input"
    if fname not in _HOSTED_FILES:
        assert call["inputs"]["runner"]["default"] == '"ubuntu-latest"', "other callers must default to hosted"


def _reaches_pool_by_hand(name: str, text: str, called: set[str]) -> bool:
    """True when a workflow other than ci.yml names the pool label itself. A `_`-prefixed file is exempt only while
    ci.yml actually calls it (so its runner arrives through the gated input); an uncalled one is not."""
    if name == "ci.yml" or (name.startswith("_") and name in called):
        return False
    # #22910: the one shared trust expression (every other workflow's runs-on) names the pool; nothing else may.
    return "autobot-heavy" in one_line(text).replace(one_line(_SHARED_RUNS_ON), "")


def test_no_other_workflow_passes_a_pool_runner() -> None:
    called = _called_files()
    for path in WORKFLOW_REACH.examined(repo_root()):
        assert not _reaches_pool_by_hand(
            path.name, path.read_text(encoding="utf-8"), called
        ), f"{path.name} reaches the pool by hand"


_UNCALLED_POOL = "jobs:\n  x:\n    runs-on: [self-hosted, autobot-heavy]\n"


@pytest.mark.parametrize(
    ("name", "text", "called", "expected"),
    [
        ("_uncalled.yml", _UNCALLED_POOL, set(), True),  # underscore alone does not exempt
        ("_called.yml", _UNCALLED_POOL, {"_called.yml"}, False),  # called by ci.yml: runner is the gated input
        ("other.yml", _UNCALLED_POOL, set(), True),
        ("other.yml", "jobs:\n  x:\n    runs-on: ubuntu-latest\n", set(), False),
        ("ci.yml", _UNCALLED_POOL, set(), False),
        (
            "other.yml",
            "jobs:\n  x:\n    runs-on: " + _SHARED_RUNS_ON + "\n",
            set(),
            False,
        ),  # #22910: the shared expression
    ],
)
def test_pool_by_hand_detector_contrast(name: str, text: str, called: set[str], expected: bool) -> None:
    assert _reaches_pool_by_hand(name, text, called) is expected


def _changes_routes(event: str, ref: str, var: str, ours: str, online: str = "2") -> bool:
    """The `changes` runs-on expression, evaluated; True = it picks the self-hosted runners. ``online`` is the `live`
    job's ``light_online`` count: `changes` waits on the light tier, never on the heavy one (#23723)."""
    expr = one_line(_jobs()["changes"]["runs-on"])
    body = expr.removeprefix("${{").removesuffix("}}").split("&& fromJSON(")[0]
    guard = "'x' == 'y'" if "ci/pr-" in ref else "'x' != 'y'"
    body = body.replace("!startsWith(github.ref, 'refs/heads/ci/pr-')", guard)
    stack = "'x' == 'x'" if ref.startswith("refs/heads/stack/") else "'x' == 'y'"
    body = body.replace("startsWith(github.ref, 'refs/heads/stack/')", stack)
    ctx = {
        "github.event_name": event,
        "github.ref": ref,
        "vars.HEAVY_RUNNER": var,
        "inputs.ours": ours,
        "needs.live.outputs.light_online": online,
    }
    return evaluate("${{" + body + "}}", ctx)


@pytest.mark.parametrize(
    ("event", "ref", "var", "ours", "expected"),
    [
        ("push", "refs/heads/main", "on", "", False),  # no CI on a push to main (owner rule 2026-12-09)
        ("push", "refs/heads/main", "off", "", False),
        ("workflow_dispatch", "refs/heads/stack/x", "on", "true", True),
        ("workflow_dispatch", "refs/heads/stack/x", "on", "false", False),
        ("workflow_dispatch", "refs/heads/stack/x", "on", "", False),
        ("workflow_dispatch", "refs/heads/ci/pr-5", "on", "true", False),
        ("workflow_dispatch", "refs/heads/feature/x", "on", "true", False),
        ("merge_group", "refs/heads/q", "on", "true", False),
        ("pull_request", "refs/pull/1/merge", "on", "true", False),
    ],
)
def test_changes_job_pool_routing_is_ours_only(event: str, ref: str, var: str, ours: str, expected: bool) -> None:
    assert _changes_routes(event, ref, var, ours) is expected


_BLOCK_INDICATORS = (">", ">-", "|", "|-")


def _runs_on_header(line: str) -> bool:
    """True for a `runs-on:` key whose value is a block scalar (`>`, `>-`, `|`, `|-`), with an optional trailing
    `# comment`. A `runs-on:` header whose value is anything else is not a block and is skipped; one that looks like a
    block header but has an unknown indicator fails loudly. Line-by-line string ops only (no backtracking regex)."""
    stripped = line.strip()
    if not stripped.startswith("runs-on:"):
        return False
    value = stripped[len("runs-on:") :].split(" #", 1)[0].strip()
    if value in _BLOCK_INDICATORS:
        return True
    assert not value.startswith((">", "|")), f"unparseable runs-on block header: {line!r}"
    return False


def _folded_runs_on_bodies(text: str) -> list[str]:
    """The normalised body of every block-scalar `runs-on:` : the lines indented deeper than the key, read line by line
    (a multi-line regex over this shape backtracks exponentially, CodeQL py/redos)."""
    lines, bodies = text.splitlines(), []
    for i, line in enumerate(lines):
        if not _runs_on_header(line):
            continue
        indent = len(line) - len(line.lstrip())
        block = []
        for nxt in lines[i + 1 :]:
            if nxt.strip() and len(nxt) - len(nxt.lstrip()) <= indent:
                break
            block.append(nxt)
        bodies.append(one_line("\n".join(block) + "\n"))
    return bodies


def _names_a_pool(body: str) -> bool:
    """#23074: both self-hosted labels are the pool -- `autobot-light` (the gates) as much as `autobot-heavy`."""
    return any(label in body for label in ("autobot-heavy", "autobot-light"))


def _ungated_pool_bodies(text: str) -> list[str]:
    """The folded runs-on bodies that name the pool without the trust gate."""
    return [
        body for body in _folded_runs_on_bodies(text) if _names_a_pool(body) and "vars.HEAVY_RUNNER == 'on'" not in body
    ]


def test_every_self_hosted_label_is_behind_the_gate() -> None:
    for fname in [p.name for p in WORKFLOW_REACH.examined(repo_root())]:
        text = (_WORKFLOWS / fname).read_text(encoding="utf-8")
        assert not _ungated_pool_bodies(text), f"{fname}: ungated"


_FOLDED_UNGATED = 'jobs:\n  x:\n    runs-on: >-\n      ${{ fromJSON(\'["self-hosted","autobot-heavy"]\') }}\n'
_FOLDED_GATED = (
    "jobs:\n  x:\n    runs-on: >-\n      ${{ vars.HEAVY_RUNNER == 'on' &&\n"
    "      fromJSON('[\"self-hosted\",\"autobot-heavy\"]') || 'ubuntu-latest' }}\n"
)


def test_folded_pool_detector_contrast() -> None:
    assert _ungated_pool_bodies(_FOLDED_UNGATED)
    assert not _ungated_pool_bodies(_FOLDED_GATED)
    assert not _ungated_pool_bodies("jobs:\n  x:\n    runs-on: >-\n      ubuntu-latest\n")


@pytest.mark.parametrize(("online", "expected"), [("2", True), ("1", True), ("0", False), ("", False)])
def test_changes_job_runs_on_the_pool_only_while_a_runner_is_online(online: str, expected: bool) -> None:
    """#22945: a trusted stack run with no light runner online (or an unknown count, #23723) runs `changes` hosted,
    never queued."""
    assert _changes_routes("workflow_dispatch", "refs/heads/stack/x", "on", "true", online) is expected
