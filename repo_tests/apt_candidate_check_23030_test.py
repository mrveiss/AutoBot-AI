# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The apt step of setup-python-suite fails loudly when a package has no candidate (#23030).

Stack runs 48535926800, 48568358234 and 48647302422 died with `E: Unable to locate package ffmpeg` three installs and
a mirror swap after the real cause, because every update was silenced (`-qq`, the fallback script's stdout sent to
/dev/null) and an exhausted `apt-get update` is advisory. The step now checks for a candidate right after the update.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404  # runs bash on the action's own function
from pathlib import Path

import pytest
import yaml
from repo_tests._paths import repo_root

_ACTION = repo_root() / ".github/actions/setup-python-suite/action.yml"


def _apt_script() -> str:
    steps = yaml.safe_load(_ACTION.read_text(encoding="utf-8"))["runs"]["steps"]
    (step,) = [s for s in steps if str(s.get("name", "")).startswith("Install CI system packages")]
    return step["run"]


def test_no_update_in_the_step_is_silenced() -> None:
    script = _apt_script()
    assert "apt-get update" in script
    assert "update -qq" not in script, "-qq hides the Err / Ign lines that name why the index lacks a package"
    assert "--primary-known-bad >/dev/null" not in script, "the fallback mirror script's output is the evidence"


def test_a_missing_candidate_is_checked_right_after_the_first_update_and_fails_the_step() -> None:
    script = _apt_script()
    update = script.index('apt_retry "update" timeout')
    check = script.index('if [ "$test_pkgs" = true ] && ! apt_has_candidate ffmpeg tesseract-ocr; then')
    prefetched = script.index("PREFETCHED_DEBS=")
    assert update < check < prefetched, "before the prefetched-deb path and before any download or mirror swap"
    block = script[check:prefetched]
    assert "apt_index_report" in block, "the sources, apt-cache policy and index file count are printed first"
    assert "::error title=CI toolchain provisioning failed (no tests ran)::apt has no candidate" in block
    assert "exit 1" in block
    assert block.index("apt_use_fallback_mirror; fi") < block.index(
        "apt has no candidate for ffmpeg or tesseract-ocr after"
    )


def test_universe_is_enabled_only_when_no_source_lists_it() -> None:
    script = _apt_script()
    assert "if apt_no_source_lists_universe; then" in script
    assert script.index("if apt_no_source_lists_universe; then") < script.index("add-apt-repository -y universe")
    assert "add-apt-repository failed" in script, "a failed repair names itself"


def _probe(tmp_path: Path, candidates: dict[str, str]) -> int:
    """The exit status of the step's own ``apt_has_candidate`` with ``apt-cache`` answering from *candidates*."""
    script = _apt_script()
    start = script.index("apt_has_candidate() {")
    function = script[start : script.index("\n}", start) + 2]
    answers = "".join(f"{pkg}) echo '  Candidate: {version}' ;; " for pkg, version in candidates.items())
    stub = f'apt-cache() {{ case "$2" in {answers}esac; }}'
    return subprocess.run(  # nosec B603  # fixed argv: bash and the action's own function
        [shutil.which("bash"), "-c", f"{stub}\n{function}\napt_has_candidate {' '.join(candidates)}"],
        env={"PATH": os.environ["PATH"]},
        cwd=tmp_path,
        capture_output=True,
        timeout=60,
        check=False,
    ).returncode


@pytest.mark.parametrize(
    ("candidates", "status"),
    [
        ({"ffmpeg": "1.0"}, 0),
        ({"ffmpeg": "(none)"}, 1),
        ({"ffmpeg": "1.0", "tesseract-ocr": "(none)"}, 1),
    ],
    ids=["candidate", "none", "second-package-none"],
)
def test_the_candidate_probe_reads_the_candidate_line_not_the_exit_status(
    tmp_path: Path, candidates: dict[str, str], status: int
) -> None:
    """`apt-cache policy` exits 0 for an unknown package, so the exit status says nothing (the premise of the bug)."""
    assert _probe(tmp_path, candidates) == status
