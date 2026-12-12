# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A sealed host venv comes only from a same-repo trusted run, under a key that covers the install code (#22944).

Pins: the venv cache keys hash the setup action and the host cache script beside the requirements; every host publish
step is gated on the caller's `trusted` input; the one expression that sets it for ci.yml never admits a
`pull_request` event and admits a pull request dispatch only from the same repository; and the script header states
that boundary. Each guard asserts its population is non-empty before it asserts anything about it.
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


def _publish_steps() -> list[dict]:
    return [s for s in _steps() if '" publish ' in str(s.get("run", "")) or " publish " in str(s.get("run", ""))]


def test_every_host_publish_step_is_gated_on_the_trusted_input() -> None:
    publishing = _publish_steps()
    assert len(publishing) >= 2, "the population (backend and SLM publish steps) must not read as empty"
    assert [s["name"] for s in publishing if "inputs.trusted == 'true'" not in s["if"]] == []


def _heavy_runner_expression() -> str:
    """The trust expression (#22975: the `route` step's HEAVY env), which `heavy_runner` is the output of."""
    changes = yaml.safe_load(_CI.read_text(encoding="utf-8"))["jobs"]["changes"]
    assert changes["outputs"]["heavy_runner"] == "${{ steps.route.outputs.heavy_runner }}"
    route = next(s for s in changes["steps"] if s.get("id") == "route")
    return route["env"]["HEAVY"]


def test_a_pull_request_event_can_never_be_trusted() -> None:
    expression = _heavy_runner_expression()
    events = set(re.findall(r"github\.event_name == '([a-z_]+)'", expression))
    # #22975: ci.yml has no push trigger any more, and its merge_group trigger routes hosted on purpose (a queued
    # group can carry another author's code), so the one event ci.yml ever trusts is workflow_dispatch.
    assert events == {"workflow_dispatch"}, events
    assert "pull_request" not in expression


def test_a_dispatched_pull_request_is_trusted_only_from_the_same_repository() -> None:
    expression = _heavy_runner_expression()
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


def test_every_caller_passes_the_same_trust_expression_and_nothing_else() -> None:
    passed = _trust_passed_to_the_action()
    assert passed, "the population (callers passing `trusted`) must not read as empty"
    assert _ROUTE_TRUST <= set(passed)
    assert [p for p in passed if p not in _ROUTE_TRUST and p[2] != "${{ needs.changes.outputs.heavy_runner }}"] == []


def test_the_script_header_states_the_publish_boundary_the_action_enforces() -> None:
    header = "".join(_SCRIPT.read_text(encoding="utf-8").splitlines(keepends=True)[:40])
    assert "publishes only from push-to-main and merge_group" not in header
    assert "same-repo workflow_dispatch" in header and "never a pull_request" in header.replace("\n# ", " ")
