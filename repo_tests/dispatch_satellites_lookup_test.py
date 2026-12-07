# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""dispatch_satellites.sh: reads every run page before dispatching (#22542); retries a 5xx dispatch (#22803)."""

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


def _dispatch(
    tmp_path,
    answers: list[str],
    attempts: str = "3",
    landed: bool = False,
    lookup_fails: bool = False,
    page2_fails: bool = False,
) -> tuple[int, int]:
    """Run the script with a `gh` whose n-th `workflow run` answers answers[n] ("ok" or an error text).

    With *landed*, the run listing shows the satellite's run once a dispatch call has been made (a dispatch that
    GitHub accepted although its reply was lost). With *lookup_fails*, the run listing errors once a dispatch call
    has been made (the lookup that decides whether to repeat is down). With *page2_fails*, page 1 of the listing
    shows the satellite's run and is full (100 runs) but page 2 errors, once a dispatch call has been made.

    Returns (exit code, number of dispatch calls)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "answers").write_text("\n".join(answers) + "\n", encoding="utf-8")
    (bin_dir / "gh").write_text(
        f"""#!/bin/bash
case "$1" in
  api)
    if [ "{int(page2_fails)}" = 1 ] && [ -s {tmp_path}/dispatches ]; then
      case "$2" in *page=2*) echo "HTTP 502" >&2; exit 1 ;; esac
      printf '.github/workflows/test-durations.yml\\n100\\n'
    elif [ "{int(lookup_fails)}" = 1 ] && [ -s {tmp_path}/dispatches ]; then
      echo "HTTP 502" >&2; exit 1
    elif [ "{int(landed)}" = 1 ] && [ -s {tmp_path}/dispatches ]; then
      printf '.github/workflows/test-durations.yml\\n1\\n'
    else
      echo '{{"workflow_runs": []}}' | jq -r "$4"
    fi ;;
  workflow)
    echo x >> {tmp_path}/dispatches
    n=$(wc -l < {tmp_path}/dispatches)
    line=$(sed -n "${{n}}p" {tmp_path}/answers); [ -n "$line" ] || line=$(tail -n 1 {tmp_path}/answers)
    [ "$line" = ok ] && exit 0
    echo "$line" >&2; exit 1 ;;
esac
""",
        encoding="utf-8",
    )
    (bin_dir / "gh").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "DISPATCH_RETRY_BACKOFF_SECONDS": "0"}
    env["GH_RETRY_BACKOFF_SECONDS"] = "0"
    env.update(GITHUB_REPOSITORY="o/r", GITHUB_REF_NAME="main", SATELLITES='["test-durations"]', PR_NUMBER="7")
    env.update(HEAD_SHA="abc123", BASE_SHA="b", BASE_REF="main", HEAD_REF="h", DISPATCH_MAX_ATTEMPTS=attempts)
    done = subprocess.run([str(_SCRIPT)], env=env, capture_output=True, text=True, cwd=tmp_path, check=False)
    return done.returncode, len((tmp_path / "dispatches").read_text(encoding="utf-8").splitlines())


_HTTP_500 = "could not create workflow dispatch event: HTTP 500"


def test_22803_a_dispatch_answered_500_then_success_is_retried_and_the_fan_out_passes(tmp_path) -> None:
    assert _dispatch(tmp_path, [_HTTP_500, "ok"]) == (0, 2)


def test_22803_a_4xx_dispatch_fails_at_once_without_a_retry(tmp_path) -> None:
    assert _dispatch(tmp_path, ["could not create workflow dispatch event: HTTP 422", "ok"]) == (1, 1)


def test_22803_a_persistent_5xx_fails_after_the_attempt_bound(tmp_path) -> None:
    assert _dispatch(tmp_path, [_HTTP_500], attempts="3") == (1, 3)


def test_22828_a_dispatch_that_timed_out_after_it_took_effect_is_not_sent_twice(tmp_path) -> None:
    assert _dispatch(tmp_path, ["Post https://api.github.com/x: i/o timeout", "ok"], landed=True) == (0, 1)


def test_a_failed_run_lookup_stops_the_retry_instead_of_dispatching_twice(tmp_path) -> None:
    """Contrast to the 500-then-success case above: there the lookup works and finds no run, so it repeats."""
    answers = ["Post https://api.github.com/x: i/o timeout", "ok"]
    assert _dispatch(tmp_path, answers, lookup_fails=True) == (1, 1)


def test_a_match_seen_on_page_one_counts_as_landed_when_page_two_fails(tmp_path) -> None:
    """The match already found is kept: the dispatch landed, so it is not repeated. Contrast: no match, lookup down."""
    answers = ["Post https://api.github.com/x: i/o timeout", "ok"]
    assert _dispatch(tmp_path, answers, page2_fails=True) == (0, 1)
