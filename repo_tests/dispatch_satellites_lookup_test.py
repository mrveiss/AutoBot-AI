# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""scripts/ci/dispatch_satellites.sh reads every page of dispatched runs before it dispatches again (#22542)."""

from __future__ import annotations

import json
import os
import subprocess

from repo_tests._paths import repo_root

_SCRIPT = repo_root() / "scripts" / "ci" / "dispatch_satellites.sh"
_TITLE = "PR #7 @ abc123"


def _run(tmp_path, pages: dict[int, list[dict]], max_pages: str = "5") -> list[str]:
    """Run the script against a fake `gh` serving *pages*; returns the logged `gh` invocations."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for number, runs in pages.items():
        (tmp_path / f"page{number}.json").write_text(json.dumps({"workflow_runs": runs}), encoding="utf-8")
    (bin_dir / "gh").write_text(
        f"""#!/bin/bash
echo "$*" >> {tmp_path}/calls
case "$1" in
  api)
    page=$(sed -n 's/.*page=\\([0-9]*\\).*/\\1/p' <<<"$2")
    f={tmp_path}/page$page.json
    [ -f "$f" ] || f={tmp_path}/empty.json
    jq -r "$4" "$f" ;;
esac
""",
        encoding="utf-8",
    )
    (bin_dir / "gh").chmod(0o755)
    (tmp_path / "empty.json").write_text('{"workflow_runs": []}', encoding="utf-8")
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "DISPATCH_LOOKUP_MAX_PAGES": max_pages}
    env.update(GITHUB_REPOSITORY="o/r", GITHUB_REF_NAME="main", SATELLITES='["test-durations"]', PR_NUMBER="7")
    env.update(HEAD_SHA="abc123", BASE_SHA="b", BASE_REF="main", HEAD_REF="h")
    subprocess.run([str(_SCRIPT)], env=env, capture_output=True, text=True, check=True, cwd=tmp_path)
    return (tmp_path / "calls").read_text(encoding="utf-8").splitlines()


def _filler(count: int) -> list[dict]:
    return [{"display_title": "other", "conclusion": "success", "path": "x"} for _ in range(count)]


def _dispatches(calls: list[str]) -> int:
    return sum(1 for c in calls if c.startswith("workflow run"))


def test_a_match_on_the_second_page_is_found_and_nothing_is_dispatched_again(tmp_path) -> None:
    match = {"display_title": _TITLE, "conclusion": None, "path": ".github/workflows/test-durations.yml"}
    calls = _run(tmp_path, {1: _filler(100), 2: [match]})
    assert _dispatches(calls) == 0, calls


def test_no_match_on_any_page_dispatches_once_and_stops_at_a_short_page(tmp_path) -> None:
    calls = _run(tmp_path, {1: _filler(100), 2: _filler(3)})
    assert _dispatches(calls) == 1, calls
    assert sum(1 for c in calls if c.startswith("api")) == 2, calls


def test_a_failed_run_for_the_head_is_still_dispatched_again(tmp_path) -> None:
    failed = {"display_title": _TITLE, "conclusion": "failure", "path": ".github/workflows/test-durations.yml"}
    assert _dispatches(_run(tmp_path, {1: [failed]})) == 1


def test_the_lookup_is_bounded_by_the_page_cap(tmp_path) -> None:
    calls = _run(tmp_path, {n: _filler(100) for n in range(1, 10)}, max_pages="3")
    assert sum(1 for c in calls if c.startswith("api")) == 3, calls
