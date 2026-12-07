# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The context7 lock-refresh workflow is manual, read-only and stays inside the current majors (#22892).

``context7-lock-refresh.yml`` is the only thing that moves ``bun.lock`` while the Dependabot version-update pause
(#22777) holds. The properties that keep it safe are read statically: it starts only by hand, its token can read and
nothing else, ``bun update`` never gets ``--latest`` (which is what crosses majors), the update runs before the
frozen install in the package directory, a guard fails the run if a declared range changed major, the lock is
uploaded after that guard, and no step writes to the repository or GitHub.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Dict, List

from repo_tests._pr_dispatch import WORKFLOWS, load, triggers

_NAME = "context7-lock-refresh.yml"
_TOOL = "autobot-infrastructure/shared/mcp/tools/context7"
_WRITES = re.compile(r"\bgit\s+(push|commit|tag)\b|\bgh\s+(pr|api|issue|release)\b|\bcurl\b.*\bapi\.github\.com\b")


def _doc() -> Dict[Any, Any]:
    return load(WORKFLOWS / _NAME)


def _steps(doc: Dict[Any, Any]) -> List[Dict[str, Any]]:
    return [step for job in doc["jobs"].values() for step in job["steps"]]


def _expand(doc: Dict[Any, Any], text: str) -> str:
    for key, value in (doc.get("env") or {}).items():
        text = text.replace("${{ env.%s }}" % key, str(value))
    return text


def _in_tool_dir(doc: Dict[Any, Any], step: Dict[str, Any]) -> bool:
    return _expand(doc, str(step.get("working-directory", ""))) == _TOOL


def _problems(doc: Dict[Any, Any]) -> List[str]:
    found: List[str] = []
    if set(triggers(doc)) != {"workflow_dispatch"}:
        found.append(f"triggers are {sorted(triggers(doc))}")
    levels = [doc.get("permissions")] + [job.get("permissions") for job in doc["jobs"].values()]
    if any(level != {"contents": "read"} for level in levels):
        found.append(f"permissions are not exactly contents: read at every level: {levels}")
    runs = [str(step.get("run", "")) for step in _steps(doc)]
    if any("--latest" in run for run in runs):
        found.append("a step passes --latest, which crosses majors")
    if any(_WRITES.search(run) for run in runs):
        found.append("a step writes to the repository or GitHub")
    return found


def _kind(doc: Dict[Any, Any], step: Dict[str, Any]) -> str:
    run = str(step.get("run", ""))
    if _in_tool_dir(doc, step) and re.search(r"\bbun update\b", run):
        return "update"
    if _in_tool_dir(doc, step) and re.search(r"\bbun install --frozen-lockfile\b", run):
        return "frozen-install"
    if "majors-before" in run and "majors-after" in run and re.search(r"\bexit 1\b", run):
        return "major-guard"
    if str(step.get("uses", "")).startswith("actions/upload-artifact@"):
        return "upload"
    return ""


def _order(doc: Dict[Any, Any]) -> List[str]:
    """The update, frozen install, major guard and upload steps, in the order they run."""
    return [kind for kind in (_kind(doc, step) for step in _steps(doc)) if kind]


def _named(doc: Dict[Any, Any], prefix: str) -> Dict[str, Any]:
    return next(step for step in _steps(doc) if str(step.get("name", "")).startswith(prefix))


def test_it_starts_by_hand_only_with_read_only_permissions_and_no_write_step() -> None:
    assert _problems(_doc()) == []
    assert triggers(_doc()) == {"workflow_dispatch": None}


def test_update_install_major_guard_and_upload_run_in_that_order() -> None:
    assert _order(_doc()) == ["update", "frozen-install", "major-guard", "upload"]


def test_the_checkout_keeps_no_credentials_and_bun_is_pinned() -> None:
    doc = _doc()
    checkout = [s for s in _steps(doc) if str(s.get("uses", "")).startswith("actions/checkout@")]
    assert checkout and all(s["with"]["persist-credentials"] is False for s in checkout)
    assert doc["env"]["BUN_VERSION"] == "1.3.0"
    assert any('"bun@${BUN_VERSION}"' in str(s.get("run", "")) for s in _steps(doc))


def test_the_refreshed_bun_lock_is_uploaded() -> None:
    doc = _doc()
    uploads = [s for s in _steps(doc) if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
    assert len(uploads) == 1
    paths = _expand(doc, str(uploads[0]["with"]["path"])).split()
    assert f"{_TOOL}/bun.lock" in paths
    assert uploads[0]["with"]["if-no-files-found"] == "error"


def test_no_run_command_interpolates_event_data() -> None:
    runs = [str(s.get("run", "")) for s in _steps(_doc())]
    assert runs and not any("${{" in run for run in runs)


def test_control_a_doctored_copy_is_flagged() -> None:
    """Non-vacuity: the detector reports each defect it exists to catch, so a clean result is not an empty scan."""
    assert len(_steps(_doc())) >= 7, "the scan found almost no steps"
    latest = copy.deepcopy(_doc())
    _named(latest, "Update the lock")["run"] = "bun update --latest"
    assert any("--latest" in p for p in _problems(latest))
    writer = copy.deepcopy(_doc())
    writer["permissions"] = {"contents": "write"}
    assert any("permissions" in p for p in _problems(writer))
    job_level = copy.deepcopy(_doc())
    job_level["jobs"]["refresh"]["permissions"] = {"contents": "read", "pull-requests": "write"}
    assert any("permissions" in p for p in _problems(job_level))
    for write in ("git push origin HEAD", "git tag v1", "curl -X POST https://api.github.com/repos/x/y/git/refs"):
        pusher = copy.deepcopy(_doc())
        _named(pusher, "Summarise what moved")["run"] = write
        assert any("writes" in p for p in _problems(pusher)), write
    scheduled = copy.deepcopy(_doc())
    scheduled[True] = {"workflow_dispatch": None, "schedule": [{"cron": "0 0 * * 0"}]}
    assert any("triggers" in p for p in _problems(scheduled))


def test_control_a_reordered_or_neutered_step_breaks_the_order() -> None:
    swapped = copy.deepcopy(_doc())
    steps = swapped["jobs"]["refresh"]["steps"]
    update, install = steps.index(_named(swapped, "Update the lock")), steps.index(_named(swapped, "Install from"))
    steps[update], steps[install] = steps[install], steps[update]
    assert _order(swapped)[:2] == ["frozen-install", "update"]
    neutered = copy.deepcopy(_doc())
    guard = _named(neutered, "Confirm no declared range")
    guard["run"] = guard["run"].replace("exit 1", "true")
    assert "major-guard" not in _order(neutered)
    removed = copy.deepcopy(_doc())
    removed["jobs"]["refresh"]["steps"].remove(_named(removed, "Confirm no declared range"))
    assert "major-guard" not in _order(removed)
