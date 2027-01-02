# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A sealed host venv comes only from a same-repo trusted run, under a key that covers the install code (#22944).

Pins: the venv cache keys hash the setup action and the host cache script beside the requirements; every host publish
step is gated on the caller's `trusted` input; the one expression that sets it for ci.yml never admits a
`pull_request` event and admits a pull request dispatch only from the same repository; and the script header states
that boundary. Every caller that can land on the pool passes that verdict or is listed with its reason, so a new one
cannot silently build outside the build lock (#23660). Each guard asserts its population is non-empty first.
"""

from __future__ import annotations

import re

import pytest
import yaml
from repo_tests._paths import repo_root

_ROOT = repo_root()
_ACTION = _ROOT / ".github/actions/setup-python-suite/action.yml"
_CI = _ROOT / ".github/workflows/ci.yml"
_SCRIPT = _ROOT / "scripts/ci/host_venv_cache.sh"
_INSTALL_CODE = ("scripts/ci/host_venv_cache.sh", ".github/actions/setup-python-suite/action.yml")


def _steps() -> list[dict]:
    return yaml.safe_load(_ACTION.read_text(encoding="utf-8"))["runs"]["steps"]


def _step(name_prefix: str) -> dict:
    (found,) = [s for s in _steps() if str(s.get("name", "")).startswith(name_prefix)]
    return found


def _key_gaps(step: dict, key_var: str) -> list[str]:
    """What a venv-path step lacks: an install-code path in INSTALL_HASH, hashFiles, or the key's hash suffix."""
    install_hash = str(step.get("env", {}).get("INSTALL_HASH", ""))
    gaps = [f"hash omits {path}" for path in _INSTALL_CODE if path not in install_hash]
    if "hashFiles(" not in install_hash:
        gaps.append("no hashFiles")
    if not re.search(key_var + r'.*-\$\{INSTALL_HASH\}"', str(step.get("run", ""))):
        gaps.append("key does not end in the hash")
    return gaps


def _venv_step(install_hash: str, key_line: str) -> dict:
    return {"env": {"INSTALL_HASH": install_hash}, "run": key_line}


_FULL_HASH = "${{ hashFiles('requirements.txt', '" + "', '".join(_INSTALL_CODE) + "') }}"
_KEY_LINE = 'echo "venv-key=venv-${OS}-${INSTALL_HASH}" >> "$GITHUB_OUTPUT"'


@pytest.mark.parametrize(
    ("step", "gaps"),
    [
        (_venv_step(_FULL_HASH, _KEY_LINE), []),
        (_venv_step(_FULL_HASH.replace(_INSTALL_CODE[0], "other.sh"), _KEY_LINE), [f"hash omits {_INSTALL_CODE[0]}"]),
        (_venv_step(_FULL_HASH.replace(_INSTALL_CODE[1], "other.yml"), _KEY_LINE), [f"hash omits {_INSTALL_CODE[1]}"]),
        (_venv_step(_FULL_HASH, 'echo "venv-key=venv-${OS}" >> "$GITHUB_OUTPUT"'), ["key does not end in the hash"]),
        (_venv_step(_FULL_HASH.replace("hashFiles(", "join("), _KEY_LINE), ["no hashFiles"]),
    ],
    ids=["valid", "missing-script-path", "missing-action-path", "missing-key-suffix", "no-hashfiles"],
)
def test_the_venv_key_detector_flags_a_hash_or_key_that_misses_the_install_code(step, gaps) -> None:
    assert _key_gaps(step, "venv-key=") == gaps


def test_both_venv_keys_hash_the_install_code() -> None:
    for name, key_var in (
        ("Resolve environment paths", "venv-key="),
        ("Resolve SLM environment paths", "slm-venv-key="),
    ):
        assert _key_gaps(_step(name), key_var) == [], name


def _publish_steps(steps: list[dict]) -> list[dict]:
    """The steps that run a publish, whether or not the script path before the verb is quoted."""
    return [s for s in steps if " publish " in str(s.get("run", ""))]


def _unguarded_publishes(steps: list[dict]) -> list[str]:
    return [s["name"] for s in _publish_steps(steps) if "inputs.trusted == 'true'" not in str(s.get("if", ""))]


@pytest.mark.parametrize(
    "command", ['bash "$HOST_CACHE" publish slm k', "bash scripts/ci/host_venv_cache.sh publish k"]
)
@pytest.mark.parametrize(
    ("condition", "unguarded"), [("inputs.trusted == 'true'", []), ("always()", ["p"])], ids=["guarded", "unguarded"]
)
def test_the_unguarded_publish_detector(command: str, condition: str, unguarded: list[str]) -> None:
    assert _unguarded_publishes([{"name": "p", "if": condition, "run": command}]) == unguarded


def test_every_host_publish_step_is_gated_on_the_trusted_input() -> None:
    assert len(_publish_steps(_steps())) >= 2, "the population (backend and SLM publish steps) must not read as empty"
    assert _unguarded_publishes(_steps()) == []


def _trust_expression() -> str:
    """The trust expression (#22975: the `route` step's HEAVY env), which every `pool` route entry is derived from."""
    changes = yaml.safe_load(_CI.read_text(encoding="utf-8"))["jobs"]["changes"]
    route = next(s for s in changes["steps"] if s.get("id") == "route")
    return route["env"]["HEAVY"]


def test_a_pull_request_event_can_never_be_trusted() -> None:
    expression = _trust_expression()
    events = set(re.findall(r"github\.event_name == '([a-z_]+)'", expression))
    # #22975: ci.yml has no push trigger any more, and its merge_group trigger routes hosted on purpose (a queued
    # group can carry another author's code), so the one event ci.yml ever trusts is workflow_dispatch.
    assert events == {"workflow_dispatch"}, events
    assert "pull_request" not in expression


def test_a_dispatched_pull_request_is_trusted_only_from_the_same_repository() -> None:
    expression = _trust_expression()
    assert "(steps.pr.outputs.is-pr != 'true' || steps.pr.outputs.same-repo == 'true')" in expression
    assert expression.index("github.event_name") < expression.index("same-repo"), "the event gate comes first"


def _trust_passed_to_the_action() -> list[tuple[str, str, str]]:
    passed = []
    for path in sorted(_ROOT.glob(".github/workflows/*.yml")):
        for name, job in ((yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("jobs") or {}).items():
            for step in job.get("steps") or []:
                if str(step.get("uses", "")).endswith("setup-python-suite") and "trusted" in (step.get("with") or {}):
                    passed.append((path.name, name, str(step["with"]["trusted"])))
    return passed


#: #23081: the per-entry trust value -- a job's own route entry, which the route step makes true only for a pool
#: entry of a trusted run (ci_shard_overflow_23081_test.py pins that derivation for both route lists).
_ROUTE_TRUST = {
    ("ci.yml", "python-shard", "${{ matrix.pool }}"),
    ("ci.yml", "provision-packages", "${{ matrix.pool }}"),
}


#: #23660: the `changes` job's verdict, for a job routed by `changes.outputs.runner`.
_VERDICT = "${{ needs.changes.outputs.trusted == 'true' }}"
_INPUT = "${{ inputs.trusted }}"
#: The reusable gates ci.yml hands that verdict to, by file and job.
_GATES = {
    "_gate-api-wiring.yml": "audit",
    "_gate-generated-types.yml": "verify-types-run",
    "_gate-startup-import-smoke.yml": "import-smoke",
    "_python-frontend-guards.yml": "frontend-guards",
}


def test_every_caller_passes_the_same_trust_expression_and_nothing_else() -> None:
    passed = _trust_passed_to_the_action()
    assert passed, "the population (callers passing `trusted`) must not read as empty"
    allowed = _ROUTE_TRUST | {(name, job, _INPUT) for name, job in _GATES.items()}
    assert set(passed) == allowed | {("ci.yml", "deployment-check", _VERDICT)}


def test_each_reusable_gate_gets_the_changes_verdict_from_its_ci_call() -> None:
    jobs = yaml.safe_load(_CI.read_text(encoding="utf-8"))["jobs"].values()
    calls = [(str(j["uses"]).rsplit("/", 1)[-1], (j.get("with") or {}).get("trusted")) for j in jobs if "uses" in j]
    assert sorted(c for c in calls if c[0] in _GATES) == sorted((name, _VERDICT) for name in _GATES)


#: Composite actions that call setup-python-suite with no `trusted`; their users count as callers.
_WRAPPERS = ("generated-types-autofix",)
_OWN_ROUTING = (
    "not under ci.yml's `changes` gate: ci.yml dispatches it with GITHUB_TOKEN, which its own #22910 expression "
    "runs hosted; a run by hand, schedule or push can take the pool, and waits for a build but never publishes"
)
#: Pool-capable callers that stay outside the publish path, each with why.
_UNLOCKED_BY_DESIGN = {
    ("_gate-security.yml", "dependency-security"): "the audit venv: its own kind and key, one caller per run",
    ("built-glob-guards.yml", "built-glob-guards"): _OWN_ROUTING,
    ("auto-fix-generated-types.yml", "autofix-types"): (
        "runs after run-generated-types fails: its backend job published the key if it got past setup, "
        "but on an SLM-only change that job is skipped, so this one can build its own copy"
    ),
    ("company-os-contract.yml", "company-os-e2e"): _OWN_ROUTING,
    ("company-os-contract.yml", "company-os-wiring-audit"): _OWN_ROUTING,
    ("dispatch-generated-types.yml", "autofix-types"): _OWN_ROUTING,
    ("import-hermeticity-sweep.yml", "sweep"): _OWN_ROUTING,
    ("llm-optimization-real-torch.yml", "real-torch"): _OWN_ROUTING,
    ("repin-reach-floors.yml", "repin"): _OWN_ROUTING,
    ("trajectory-eval.yml", "trajectory-eval"): _OWN_ROUTING,
}


def _builds_unlocked(job: dict, step: dict) -> bool:
    """A step that sets up the suite venv on a runner that is not a literal hosted one, with no `trusted`."""
    if not str(step.get("uses", "")).endswith(("setup-python-suite", *_WRAPPERS)):
        return False
    return not str(job.get("runs-on", "")).startswith("ubuntu-") and "trusted" not in (step.get("with") or {})


@pytest.mark.parametrize(
    ("runs_on", "uses", "inputs", "unlocked"),
    [
        ("${{ fromJSON(inputs.runner) }}", "./.github/actions/setup-python-suite", {}, True),
        ("${{ fromJSON(inputs.runner) }}", "./.github/actions/generated-types-autofix", {}, True),
        ("${{ fromJSON(inputs.runner) }}", "./.github/actions/setup-python-suite", {"trusted": _INPUT}, False),
        ("ubuntu-latest", "./.github/actions/setup-python-suite", {}, False),
        ("${{ fromJSON(inputs.runner) }}", "actions/checkout@v7", {}, False),
    ],
    ids=["pool-no-trust", "pool-wrapper", "pool-trusted", "hosted", "other-step"],
)
def test_the_unlocked_caller_detector(runs_on: str, uses: str, inputs: dict, unlocked: bool) -> None:
    assert _builds_unlocked({"runs-on": runs_on}, {"uses": uses, "with": inputs}) is unlocked


def test_every_pool_capable_caller_passes_trusted_or_is_listed() -> None:
    found = set()
    for path in sorted(_ROOT.glob(".github/workflows/*.yml")):
        for name, job in ((yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("jobs") or {}).items():
            if any(_builds_unlocked(job, step) for step in job.get("steps") or []):
                found.add((path.name, name))
    assert found == set(_UNLOCKED_BY_DESIGN), "pass `trusted`, or list the job with its reason (drop a stale entry)"


def test_no_unlisted_composite_action_wraps_the_suite_setup() -> None:
    wrappers = [
        path.parent.name
        for path in sorted(_ROOT.glob(".github/actions/*/action.yml"))
        for step in yaml.safe_load(path.read_text(encoding="utf-8"))["runs"].get("steps") or []
        if str(step.get("uses", "")).endswith("setup-python-suite")
    ]
    assert wrappers == list(_WRAPPERS)


def test_the_script_header_states_the_publish_boundary_the_action_enforces() -> None:
    header = "".join(_SCRIPT.read_text(encoding="utf-8").splitlines(keepends=True)[:40])
    assert "publishes only from push-to-main and merge_group" not in header
    assert "same-repo workflow_dispatch" in header and "never a pull_request" in header.replace("\n# ", " ")


def test_the_quality_tools_venv_is_published_only_by_a_trusted_run() -> None:
    action = yaml.safe_load((_ROOT / ".github/actions/quality-tools-venv/action.yml").read_text(encoding="utf-8"))
    assert action["inputs"]["trusted"]["default"] == "false"
    steps = action["runs"]["steps"]
    assert _publish_steps(steps), "the population (publish steps) must not read as empty"
    assert _unguarded_publishes(steps) == []
    gate = yaml.safe_load((_ROOT / ".github/workflows/_gate-code-quality.yml").read_text(encoding="utf-8"))
    uses = [
        s
        for job in gate["jobs"].values()
        for s in job.get("steps") or []
        if str(s.get("uses", "")).endswith("quality-tools-venv")
    ]
    assert uses and {str(s["with"].get("trusted")) for s in uses} == {_INPUT}
    (call,) = [
        j
        for j in yaml.safe_load(_CI.read_text(encoding="utf-8"))["jobs"].values()
        if str(j.get("uses", "")).endswith("_gate-code-quality.yml")
    ]
    assert call["with"]["trusted"] == _VERDICT
