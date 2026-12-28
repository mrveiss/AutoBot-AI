# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The context7 lock-refresh workflow is manual, read-only and stays inside the declared ranges (#22892, #22894).

``context7-lock-refresh.yml`` is the only thing that moves ``bun.lock`` while the Dependabot version-update pause
(#22777) holds. The properties that keep it safe are read statically: it starts only by hand, its token can read and
nothing else, no step passes ``--latest`` (which is what crosses majors), every ``bun install``/``update``/``add``
passes ``--ignore-scripts`` as an argument (a redirect target naming it does not count), the lock is deleted and
re-resolved before the frozen install in the package directory, a guard fails the run if a declared range changed
major, the lock is uploaded after those checks, and no step writes to the repository or GitHub. The stability step
(the installs pack-dxt.sh runs must leave the lock byte-identical) is also EXECUTED against a fake ``bun``: an
unchanged lock passes and a rewritten one fails the step, so a disabled or inverted comparison cannot pass.
"""

from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

from repo_tests._pr_dispatch import REPO_ROOT, WORKFLOWS, load, triggers

_NAME = "context7-lock-refresh.yml"
_TOOL = "autobot-infrastructure/shared/mcp/tools/context7"
# A bun command that installs packages (and so could run their lifecycle scripts), in command position: at a line
# start or after `;`, `&`, `|`, `(`, `{`, `!`, `then`, `else`, `do`, `if`, `time`, `env`, `exec`, `sudo`, `nohup` or
# `xargs`, optionally behind `NAME=value` assignments. Group 1 is that one command up to the next separator or a `#`
# comment, so each command of a `then … else …` line is checked on its own and a trailing `# --ignore-scripts`
# comment does not count. `\`-continued lines are joined first (`_joined`). Prose that mentions bun (an `echo` text)
# is not in command position, and `sh …/install-bun.sh` (which installs bun itself) is no bun command. A keyword
# inside quoted prose (`echo "… then bun install"`) can match; that errs towards flagging, never towards passing.
# Each `NAME=value` prefix splits one way only: the name has no `=` and does not start with a digit, the value holds
# no whitespace or separator or command-start character, and only spaces or tabs follow it, so the repetition cannot
# backtrack; the gap after a start is spaces or tabs only, so no start rescans across lines (CodeQL py/redos alert
# 1356); a keyword start never follows `=` or a word character, so it cannot restart inside an assignment run.
_BUN_INSTALLS = re.compile(
    r"(?:^|[;&|({!]|(?<![=\w])(?:then|else|do|if|time|env|exec|sudo|nohup|xargs)\b)[ \t]*"
    r"(?:[A-Za-z_]\w*=[^\s;&|({!]*[ \t]+)*"
    r"(bun\s+(?:install|i|update|add)\b[^;&|\n#]*)",
    re.M,
)


def _joined(run: str) -> str:
    """A `run:` block with its `\\`-newline continuations joined, so a flag on a continuation line is read."""
    return re.sub(r"\\\n\s*", " ", run)


# A redirection and its target (`> f`, `>> f`, `2> f`, `< f`): a file name is not an argument to the command.
_REDIRECT = re.compile(r"(?<!\d)\d*(?:>>?|<)\s*\S+")


def _passes_the_flag(command: str) -> bool:
    """`--ignore-scripts` is an argument token of *command*, not part of a redirect target or another word."""
    return "--ignore-scripts" in _REDIRECT.sub(" ", command).split()


# How GitHub runs a `run:` block under `shell: bash`, and a `bun` that logs its arguments, creates node_modules,
# and appends to bun.lock when its arguments hold the word in BUN_REWRITES_ON.
_SHELL = ("bash", "--noprofile", "--norc", "-eo", "pipefail", "-c")
_FAKE_BUN = """#!/bin/bash
echo "$*" >> "$BUN_CALLS"
mkdir -p node_modules
case " $* " in *" $BUN_REWRITES_ON "*) echo rewritten >> bun.lock ;; esac
"""
# The installs pack-dxt.sh runs, in its order, each with the flag.
_PACK_DXT_INSTALLS = ["install --ignore-scripts", "install --production --ignore-scripts", "install --ignore-scripts"]


def _run_stability(base: Path, run: str, rewrites_on: str) -> Tuple[int, str, List[str]]:
    """Execute *run* in a package dir holding a bun.lock, with the fake `bun` first on PATH."""
    work = Path(tempfile.mkdtemp(dir=base))
    for sub in ("bin", "runner", "pkg"):
        (work / sub).mkdir()
    (work / "bin" / "bun").write_text(_FAKE_BUN, encoding="utf-8")
    (work / "bin" / "bun").chmod(0o755)
    (work / "pkg" / "bun.lock").write_text("{}\n", encoding="utf-8")
    env = {**os.environ, "PATH": f"{work / 'bin'}:{os.environ['PATH']}", "RUNNER_TEMP": str(work / "runner")}
    env.update(BUN_CALLS=str(work / "calls"), BUN_REWRITES_ON=rewrites_on)
    done = subprocess.run([*_SHELL, run], env=env, cwd=work / "pkg", capture_output=True, text=True, timeout=60)
    calls = work / "calls"
    logged = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
    return done.returncode, done.stdout + done.stderr, logged


def _stability_holds(base: Path, run: str) -> bool:
    """An unchanged lock passes after pack-dxt's three installs; a lock any of them rewrites fails the step."""
    code, _, calls = _run_stability(base, run, "never")
    if code != 0 or calls != _PACK_DXT_INSTALLS:
        return False
    for trigger in ("--production", "install"):
        code, out, _ = _run_stability(base, run, trigger)
        if code == 0 or "rewritten by the" not in out:
            return False
    return True


# The steps that run a bun install, by name prefix: every one must keep `--ignore-scripts`.
_INSTALL_STEPS = ("Re-resolve the lock", "Install from", "The refreshed lock is unchanged")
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
    installs = [match.group(1) for run in runs for match in _BUN_INSTALLS.finditer(_joined(run))]
    if not installs or not all(_passes_the_flag(command) for command in installs):
        found.append(f"a bun install/update/add runs lifecycle scripts (no --ignore-scripts): {installs}")
    return found


def _kind(doc: Dict[Any, Any], step: Dict[str, Any]) -> str:
    run = str(step.get("run", ""))
    if _in_tool_dir(doc, step) and re.search(r"\brm -f bun\.lock\n\s*bun install --ignore-scripts\s*$", run):
        return "re-resolve"
    if _in_tool_dir(doc, step) and re.search(r"\bbun install --frozen-lockfile\b", run):
        return "frozen-install"
    if _in_tool_dir(doc, step) and re.search(r"\bcmp -s bun\.lock\b", run) and re.search(r"\bexit 1\b", run):
        return "stable"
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


def test_re_resolve_install_stability_major_guard_and_upload_run_in_that_order() -> None:
    assert _order(_doc()) == ["re-resolve", "frozen-install", "stable", "major-guard", "upload"]


def test_the_checkout_keeps_no_credentials_and_bun_is_pinned() -> None:
    """bun's version lives once, in package.json `packageManager`; the workflow installs it via install-bun.sh."""
    doc = _doc()
    checkout = [s for s in _steps(doc) if str(s.get("uses", "")).startswith("actions/checkout@")]
    assert checkout and all(s["with"]["persist-credentials"] is False for s in checkout)
    package = json.loads((REPO_ROOT / _TOOL / "package.json").read_text(encoding="utf-8"))
    assert re.fullmatch(r"bun@\d+\.\d+\.\d+", package.get("packageManager", "")), package.get("packageManager")
    assert "BUN_VERSION" not in (doc.get("env") or {}), "a second copy of the bun version"
    assert any(str(s.get("run", "")).strip() == 'sh "${TOOL_DIR}/scripts/install-bun.sh"' for s in _steps(doc))
    assert (REPO_ROOT / _TOOL / "scripts" / "install-bun.sh").is_file()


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
    _named(latest, "Re-resolve the lock")["run"] = "bun update --latest --ignore-scripts"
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
    resolve, install = steps.index(_named(swapped, "Re-resolve the lock")), steps.index(_named(swapped, "Install from"))
    steps[resolve], steps[install] = steps[install], steps[resolve]
    assert _order(swapped)[:2] == ["frozen-install", "re-resolve"]
    kept_lock = copy.deepcopy(_doc())
    _named(kept_lock, "Re-resolve the lock")["run"] = "bun install --ignore-scripts\n"
    assert "re-resolve" not in _order(kept_lock)
    neutered = copy.deepcopy(_doc())
    guard = _named(neutered, "Confirm no declared range")
    guard["run"] = guard["run"].replace("exit 1", "true")
    assert "major-guard" not in _order(neutered)
    removed = copy.deepcopy(_doc())
    removed["jobs"]["refresh"]["steps"].remove(_named(removed, "Confirm no declared range"))
    assert "major-guard" not in _order(removed)


def test_control_a_neutered_stability_check_is_not_recognised() -> None:
    """mcp-dxt-pack run 47950174758: a frozen-valid lock that a plain install rewrites must never be uploaded."""
    neutered = copy.deepcopy(_doc())
    check = _named(neutered, "The refreshed lock is unchanged")
    check["run"] = check["run"].replace("exit 1", "true")
    assert "stable" not in _order(neutered)
    no_compare = copy.deepcopy(_doc())
    check = _named(no_compare, "The refreshed lock is unchanged")
    check["run"] = check["run"].replace("cmp -s bun.lock", "true")
    assert "stable" not in _order(no_compare)


def test_the_stability_step_passes_an_unchanged_lock_and_fails_a_rewritten_one(tmp_path: Path) -> None:
    """The real step, executed: pack-dxt's three installs run with the flag, and any lock rewrite fails it."""
    assert _stability_holds(tmp_path, _named(_doc(), "The refreshed lock is unchanged")["run"])


def test_control_a_disabled_inverted_or_neutered_stability_step_does_not_hold(tmp_path: Path) -> None:
    """CodeRabbit on #22899: a step that still names `cmp -s` and `exit 1` but never fails a rewrite is caught."""
    run = _named(_doc(), "The refreshed lock is unchanged")["run"]
    assert "if ! cmp -s bun.lock" in run and "exit 1" in run
    doctored = (
        f"if false; then\n{run}fi\n",
        run.replace("if ! cmp -s bun.lock", "if cmp -s bun.lock"),
        run.replace("exit 1", "true"),
    )
    for broken in doctored:
        assert not _stability_holds(tmp_path, broken), broken


def test_control_dropping_ignore_scripts_from_either_install_is_flagged() -> None:
    """Coordinator review of #22895: the flag cannot silently go away from any install step."""
    for prefix in _INSTALL_STEPS:
        dropped = copy.deepcopy(_doc())
        step = _named(dropped, prefix)
        assert "--ignore-scripts" in step["run"], prefix
        step["run"] = step["run"].replace(" --ignore-scripts", "")
        assert any("--ignore-scripts" in p for p in _problems(dropped)), prefix
    one_branch = copy.deepcopy(_doc())
    step = _named(one_branch, "The refreshed lock is unchanged")
    assert "--production --ignore-scripts" in step["run"]
    step["run"] = step["run"].replace("--production --ignore-scripts", "--production")
    assert any("--ignore-scripts" in p for p in _problems(one_branch)), "one branch of a then/else line lost the flag"
    no_install = copy.deepcopy(_doc())
    for prefix in _INSTALL_STEPS:
        no_install["jobs"]["refresh"]["steps"].remove(_named(no_install, prefix))
    assert any("--ignore-scripts" in p for p in _problems(no_install)), "an install-free copy must not pass vacuously"


def test_control_a_flagless_install_in_any_command_form_is_flagged() -> None:
    """The scan reads commands wherever bash runs them, and a comment naming the flag does not count as the flag."""
    forms = (
        "if ! bun install; then exit 1; fi",
        "{ bun install; }",
        "time bun install",
        "CI=1 bun install",
        "bun install  # --ignore-scripts",
        "env CI=1 bun install",
        "sudo bun install",
        "bun install \\\n  --frozen-lockfile",
        "bun install > bun-install--ignore-scripts.log",
        "bun install 2>>err--ignore-scripts",
        "bun install --ignore-scripts-x",
    )
    for form in forms:
        doc = copy.deepcopy(_doc())
        _named(doc, "Summarise what moved")["run"] = form
        assert any("--ignore-scripts" in p for p in _problems(doc)), form


def test_a_flag_on_a_continuation_line_counts() -> None:
    """Contrast to the flagless forms: `bun install \\` + `--ignore-scripts` on the next line is a flagged install."""
    doc = copy.deepcopy(_doc())
    _named(doc, "Summarise what moved")["run"] = "bun install \\\n  --ignore-scripts\n"
    assert _problems(doc) == []
    _named(doc, "Summarise what moved")["run"] = "bun install --ignore-scripts > install.log 2>&1\n"
    assert _problems(doc) == [], "a redirect after the flag leaves the flag an argument"
