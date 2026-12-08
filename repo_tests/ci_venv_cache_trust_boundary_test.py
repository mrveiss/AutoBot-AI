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


def test_both_venv_keys_hash_the_install_code() -> None:
    for name, key_var in (
        ("Resolve environment paths", "venv-key="),
        ("Resolve SLM environment paths", "slm-venv-key="),
    ):
        step = _step(name)
        assert all(path in step["env"]["INSTALL_HASH"] for path in _INSTALL_CODE), name
        assert "hashFiles(" in step["env"]["INSTALL_HASH"]
        assert re.search(key_var + r'.*-\$\{INSTALL_HASH\}"', step["run"]), f"{name}: the key does not end in the hash"


def _publish_steps() -> list[dict]:
    return [s for s in _steps() if '" publish ' in str(s.get("run", "")) or " publish " in str(s.get("run", ""))]


def test_every_host_publish_step_is_gated_on_the_trusted_input() -> None:
    publishing = _publish_steps()
    assert len(publishing) >= 2, "the population (backend and SLM publish steps) must not read as empty"
    assert [s["name"] for s in publishing if "inputs.trusted == 'true'" not in s["if"]] == []


def _heavy_runner_expression() -> str:
    jobs = yaml.safe_load(_CI.read_text(encoding="utf-8"))["jobs"]
    return jobs["changes"]["outputs"]["heavy_runner"]


def test_a_pull_request_event_can_never_be_trusted() -> None:
    expression = _heavy_runner_expression()
    events = set(re.findall(r"github\.event_name == '([a-z_]+)'", expression))
    assert events == {"merge_group", "workflow_dispatch", "push"}, events
    assert "pull_request" not in expression


def test_a_dispatched_pull_request_is_trusted_only_from_the_same_repository() -> None:
    expression = _heavy_runner_expression()
    assert "(steps.pr.outputs.is-pr != 'true' || steps.pr.outputs.same-repo == 'true')" in expression
    assert expression.index("github.event_name") < expression.index("same-repo"), "the event gate comes first"


def _trust_passed_to_the_action() -> list[tuple[str, str]]:
    passed = []
    for path in sorted(p for p in (_ROOT / ".github/workflows").iterdir() if p.suffix == ".yml"):
        for job in (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("jobs", {}).values():
            for step in job.get("steps") or []:
                if str(step.get("uses", "")).endswith("setup-python-suite") and "trusted" in (step.get("with") or {}):
                    passed.append((path.name, str(step["with"]["trusted"])))
    return passed


def test_every_caller_passes_the_same_trust_expression_and_nothing_else() -> None:
    passed = _trust_passed_to_the_action()
    assert passed, "the population (callers passing `trusted`) must not read as empty"
    assert [p for p in passed if p[1] != "${{ needs.changes.outputs.heavy_runner }}"] == []


def test_the_script_header_states_the_publish_boundary_the_action_enforces() -> None:
    header = "".join(_SCRIPT.read_text(encoding="utf-8").splitlines(keepends=True)[:40])
    assert "publishes only from push-to-main and merge_group" not in header
    assert "same-repo workflow_dispatch" in header and "never a pull_request" in header.replace("\n# ", " ")
