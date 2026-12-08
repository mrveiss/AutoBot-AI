# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The shared suite venv is saved as built, and no caller installs into it (#22943).

`setup-python-suite` restores the venv with the restore-only cache action and saves it explicitly right after the
pinned install and its verify step, so a caller that goes on to `pip install` extras can no longer leave a mutated
venv under the content key the python-suite shards share. Callers that need extras create an overlay venv first
(`scripts/ci/overlay_venv.sh`). Each guard asserts its population is non-empty before it asserts anything about it.
"""

from __future__ import annotations

import re

import pytest
import yaml
from repo_tests._paths import repo_root

_ROOT = repo_root()
_GITHUB = _ROOT / ".github"
_ACTION = _GITHUB / "actions/setup-python-suite/action.yml"
_OVERLAY = "scripts/ci/overlay_venv.sh"
_PIP_INSTALL = re.compile(r"\bpip3?\s+install\b")


def _action_steps() -> list[dict]:
    return yaml.safe_load(_ACTION.read_text(encoding="utf-8"))["runs"]["steps"]


def _index(steps: list[dict], name_prefix: str) -> int:
    (found,) = [i for i, s in enumerate(steps) if str(s.get("name", "")).startswith(name_prefix)]
    return found


def test_the_venv_restores_are_restore_only() -> None:
    steps = {s.get("id"): s for s in _action_steps() if s.get("id")}
    for restore in ("venv-cache", "venv-cache-slm"):
        assert steps[restore]["uses"].startswith("actions/cache/restore@"), restore
    assert [s["name"] for s in _action_steps() if str(s.get("uses", "")).startswith("actions/cache@")] == []


def test_each_venv_is_saved_after_its_pinned_install_and_verify_and_before_any_caller_step() -> None:
    steps = _action_steps()
    pairs = [
        ("Install Python dependencies", "Verify the environment is complete", "Save the virtualenv"),
        ("Install SLM Python dependencies", "Verify the SLM environment is complete", "Save the SLM virtualenv"),
    ]
    for install, verify, save in pairs:
        assert _index(steps, install) < _index(steps, verify) < _index(steps, save), save
        assert steps[_index(steps, save)]["uses"].startswith("actions/cache/save@"), save
        assert steps[_index(steps, save)]["if"], f"{save}: saves on a miss only"
    assert _index(steps, "Save the virtualenv") < len(steps) - 1, "the action keeps running after the save"


def _jobs_and_composites() -> list[tuple[str, list[dict]]]:
    found = []
    for path in sorted([*_ROOT.glob(".github/workflows/*.yml"), *_ROOT.glob(".github/actions/*/action.yml")]):
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for job in (doc.get("jobs") or {}).values():
            found.append((path.name, job.get("steps") or []))
        if isinstance(doc.get("runs"), dict) and path != _ACTION:
            found.append((f"{path.parent.name}/{path.name}", doc["runs"].get("steps") or []))
    return found


def _uses_suite(step: dict) -> bool:
    return str(step.get("uses", "")).endswith("/setup-python-suite")


def _code_lines(run: str) -> str:
    """The executable lines of a run script: a commented-out line is not a call."""
    return "\n".join(line for line in run.splitlines() if not line.lstrip().startswith("#"))


def _suite_installs(steps: list[dict]) -> list[tuple[str, bool]]:
    """Each pip install after the suite setup, as (step name, whether an executed overlay call came before it)."""
    installs = []
    overlay_seen = False
    suite_seen = False
    for step in steps:
        suite_seen = suite_seen or _uses_suite(step)
        code = _code_lines(str(step.get("run", "")))
        overlay_seen = overlay_seen or (suite_seen and _OVERLAY in code)
        if suite_seen and _PIP_INSTALL.search(code):
            installs.append((str(step.get("name")), overlay_seen))
    return installs


_SUITE = {"uses": "./.github/actions/setup-python-suite"}
_OVERLAY_CALL = f"bash {_OVERLAY}"
_INSTALL = "python -m pip install extra"


@pytest.mark.parametrize(
    ("steps", "offenders"),
    [
        ([_SUITE, {"name": "o", "run": _OVERLAY_CALL}, {"name": "i", "run": _INSTALL}], []),
        ([_SUITE, {"name": "o", "run": f"set -e\n{_OVERLAY_CALL}"}, {"name": "i", "run": _INSTALL}], []),
        ([_SUITE, {"name": "o", "run": f"# {_OVERLAY_CALL}"}, {"name": "i", "run": _INSTALL}], ["i"]),
        ([_SUITE, {"name": "o", "run": f"  # {_OVERLAY_CALL}\n{_INSTALL}"}], ["o"]),
        ([_SUITE, {"name": "i", "run": _INSTALL}], ["i"]),
        ([{"name": "i", "run": _INSTALL}, _SUITE], []),
        ([_SUITE, {"name": "c", "run": f"# {_INSTALL}"}], []),
    ],
    ids=[
        "overlay-then-install",
        "overlay-in-script",
        "commented-overlay",
        "same-step-comment",
        "no-overlay",
        "install-before-suite",
        "commented-install",
    ],
)
def test_the_overlay_detector_ignores_comments_and_flags_uncovered_installs(steps, offenders) -> None:
    assert [name for name, covered in _suite_installs(steps) if not covered] == offenders


def test_no_step_after_the_suite_setup_installs_without_an_overlay() -> None:
    users = [(name, steps) for name, steps in _jobs_and_composites() if any(_uses_suite(s) for s in steps)]
    assert len(users) >= 10, "the population (jobs using the suite venv) must not read as empty"
    installing = 0
    offenders = []
    for name, steps in users:
        installs = _suite_installs(steps)
        installing += len(installs)
        offenders += [f"{name}: {step}" for step, covered in installs if not covered]
    assert installing >= 5, "the population (caller-side installs) must not read as empty"
    assert offenders == [], f"pip-installs into the shared venv: {offenders}"


def test_the_overlay_script_leaves_the_shared_venv_alone() -> None:
    text = (_ROOT / _OVERLAY).read_text(encoding="utf-8")
    assert "python -m venv" in text and ".pth" in text
    assert "pip install" not in text, "the script builds the overlay; it installs nothing into any venv"
