# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The shared frontend setup action and its workflow caller (#22114).

``.github/actions/setup-frontend`` is the one home of setup-node on ``.nvmrc``, the npm cache and the dependency install.
ci.yml's ``frontend-related-specs`` calls it (the inline ``frontend-tests`` job was removed in #23520).
This file pins the action's
install rules (``npm ci`` only, a failed install collected and failing the step after the
loop) and that the caller passes what it needs. What it does not cover: that the action runs on a runner.
"""

from __future__ import annotations

from typing import Any

import yaml
from repo_tests._paths import repo_root

_ROOT = repo_root()
_SUITE = _ROOT / ".github" / "workflows" / "ci.yml"
_SETUP_ACTION = "./.github/actions/setup-frontend"


def _action_step(name: str) -> dict[str, Any]:
    action = yaml.safe_load((_ROOT / ".github/actions/setup-frontend/action.yml").read_text(encoding="utf-8"))
    return next(s for s in action["runs"]["steps"] if s.get("name") == name)


def _ci_setup_inputs() -> dict[str, Any]:
    jobs = yaml.safe_load(_SUITE.read_text(encoding="utf-8"))["jobs"]
    suite = jobs["frontend-related-specs"]["steps"]
    return next(s for s in suite if s.get("uses") == _SETUP_ACTION)["with"]


def test_node_is_set_up_by_the_one_setup_action() -> None:
    """The caller uses the ONE setup action (#22114); the action holds the setup-node pin, .nvmrc, cache and ``npm ci``."""
    theirs = _ci_setup_inputs()
    assert "allow-install-fallback" not in theirs, "the test job always installs with npm ci"
    lockfiles = theirs["cache-dependency-path"].split()
    assert lockfiles and all((_ROOT / lock).is_file() for lock in lockfiles)
    node = _action_step("Setup Node.js")
    assert node["uses"].startswith("actions/setup-node@") and node["with"]["node-version-file"] == ".nvmrc"
    install = _action_step("Install frontend dependencies")
    assert install["env"]["CYPRESS_INSTALL_BINARY"] == "0" and "npm ci" in install["run"]


def test_the_setup_action_always_installs_with_npm_ci_and_has_no_install_fallback() -> None:
    """The ``allow-install-fallback`` input (``npm install`` where no lock is committed) served only the retired
    pre-board lane's own-specs job (#22910); no caller uses it, so the input and its branch are gone."""
    action = yaml.safe_load((_ROOT / ".github/actions/setup-frontend/action.yml").read_text(encoding="utf-8"))
    install = _action_step("Install frontend dependencies")
    assert "npm ci || exit 1" in install["run"], "inside the subshell that is the left side of `||` errexit is off"
    assert "npm install" not in install["run"] and "ALLOW_FALLBACK" not in install["env"]
    assert "allow-install-fallback" not in action["inputs"]


def test_a_failed_install_does_not_stop_the_other_packages_and_fails_the_step_after_the_loop() -> None:
    run = _action_step("Install frontend dependencies")["run"]
    loop_end = run.index("done\n")
    collect = run.index('failed="$failed $dir"')
    assert collect < loop_end, "the failure is collected inside the loop"
    assert "exit 1" not in run[collect:loop_end], "the loop never exits early"
    assert run.index('if [ -n "$failed" ]') > loop_end and run.rstrip().endswith("fi")
