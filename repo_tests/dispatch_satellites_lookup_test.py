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


def _run(
    tmp_path, pages: dict[int, list[dict]], max_pages: str = "5", extra: dict[str, str] | None = None
) -> list[str]:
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
    case "$2" in */actions/workflows/*) echo 1; exit 0 ;; esac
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
    env.update(extra or {})
    subprocess.run([str(_SCRIPT)], env=env, capture_output=True, text=True, check=True, cwd=tmp_path)
    return (tmp_path / "calls").read_text(encoding="utf-8").splitlines()


def _filler(count: int) -> list[dict]:
    return [{"display_title": "other", "conclusion": "success", "path": "x"} for _ in range(count)]


def _dispatches(calls: list[str]) -> int:
    return sum(1 for c in calls if c.startswith("workflow run"))


def _run_listings(calls: list[str]) -> int:
    """Run-listing reads only: the per-satellite workflow lookup (#22885) is also an `api` call."""
    return sum(1 for c in calls if c.startswith("api") and "/actions/runs" in c)


def test_a_match_on_the_second_page_is_found_and_nothing_is_dispatched_again(tmp_path) -> None:
    match = {"display_title": _TITLE, "conclusion": None, "path": ".github/workflows/test-durations.yml"}
    calls = _run(tmp_path, {1: _filler(100), 2: [match]})
    assert _dispatches(calls) == 0, calls


def test_no_match_on_any_page_dispatches_once_and_stops_at_a_short_page(tmp_path) -> None:
    calls = _run(tmp_path, {1: _filler(100), 2: _filler(3)})
    assert _dispatches(calls) == 1, calls
    assert _run_listings(calls) == 2, calls


def test_a_failed_run_for_the_head_is_still_dispatched_again(tmp_path) -> None:
    failed = {"display_title": _TITLE, "conclusion": "failure", "path": ".github/workflows/test-durations.yml"}
    assert _dispatches(_run(tmp_path, {1: [failed]})) == 1


def test_the_lookup_is_bounded_by_the_page_cap(tmp_path) -> None:
    calls = _run(tmp_path, {n: _filler(100) for n in range(1, 10)}, max_pages="3")
    assert _run_listings(calls) == 3, calls


def _dispatch(
    tmp_path,
    answers: list[str],
    attempts: str = "3",
    landed: bool = False,
    lookup_fails: bool = False,
    page2_fails: bool = False,
) -> tuple[int, int]:
    done, keys = _dispatch_run(tmp_path, answers, attempts, landed, lookup_fails, page2_fails)
    return done.returncode, len(keys)


def _dispatch_run(
    tmp_path,
    answers: list[str],
    attempts: str = "3",
    landed: bool = False,
    lookup_fails: bool = False,
    page2_fails: bool = False,
    satellites: str = '["test-durations"]',
    workflow_errors: dict[str, str] | None = None,
    base_answers: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """Run the script with a `gh` whose n-th `workflow run` answers answers[n] ("ok" or an error text).

    With *landed*, the run listing shows the satellite's run once a dispatch call has been made (a dispatch that
    GitHub accepted although its reply was lost). With *lookup_fails*, the run listing errors once a dispatch call
    has been made (the lookup that decides whether to repeat is down). With *page2_fails*, page 1 of the listing
    shows the satellite's run and is full (100 runs) but page 2 errors, once a dispatch call has been made.

    *workflow_errors* maps a satellite key to the error its workflow lookup (#22885) answers; any other satellite's
    lookup succeeds.

    *base_answers* maps a satellite key to what the base-commit file check (#22888, asked only after a 404) answers:
    "present" (the file exists at BASE_SHA) or an error text; any other satellite's file is absent (HTTP 404).

    Returns (the finished process, the workflow files the dispatch calls named)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "answers").write_text("\n".join(answers) + "\n", encoding="utf-8")
    lookup_cases = "".join(
        f'      */actions/workflows/{key}.yml) echo "{text}" >&2; exit 1 ;;\n'
        for key, text in (workflow_errors or {}).items()
    )
    for key, text in (base_answers or {}).items():
        action = "echo .github; exit 0" if text == "present" else f'echo "{text}" >&2; exit 1'
        lookup_cases += f"      */contents/.github/workflows/{key}.yml*) {action} ;;\n"
    lookup_cases += '      */contents/*) echo "gh: Not Found (HTTP 404)" >&2; exit 1 ;;\n'
    (bin_dir / "gh").write_text(
        f"""#!/bin/bash
case "$1" in
  api)
    case "$2" in
{lookup_cases}      */actions/workflows/*) echo 1; exit 0 ;;
    esac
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
    echo "$3" >> {tmp_path}/dispatches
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
    env.update(GITHUB_REPOSITORY="o/r", GITHUB_REF_NAME="main", SATELLITES=satellites, PR_NUMBER="7")
    env.update(HEAD_SHA="abc123", BASE_SHA="b", BASE_REF="main", HEAD_REF="h", DISPATCH_MAX_ATTEMPTS=attempts)
    env["GH_RETRY_ATTEMPTS"] = "2"
    done = subprocess.run([str(_SCRIPT)], env=env, capture_output=True, text=True, cwd=tmp_path, check=False)
    log = tmp_path / "dispatches"
    return done, (log.read_text(encoding="utf-8").splitlines() if log.exists() else [])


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


_TWO = '["mcp-dxt-pack", "test-durations"]'
_NOT_FOUND = "gh: Not Found (HTTP 404)"


def test_22885_a_satellite_new_in_the_pull_request_is_skipped_and_the_rest_are_dispatched(tmp_path) -> None:
    done, keys = _dispatch_run(tmp_path, ["ok"], satellites=_TWO, workflow_errors={"mcp-dxt-pack": _NOT_FOUND})
    assert done.returncode == 0, done.stderr
    assert keys == ["test-durations.yml"], keys
    assert "skip mcp-dxt-pack: new in this pull request" in done.stdout
    assert "::notice" in done.stdout
    assert "satellite-dispatch-failed" not in done.stdout


def test_22888_a_404_for_a_file_present_at_the_base_fails_that_satellite_closed(tmp_path) -> None:
    done, keys = _dispatch_run(
        tmp_path,
        ["ok"],
        satellites=_TWO,
        workflow_errors={"mcp-dxt-pack": _NOT_FOUND},
        base_answers={"mcp-dxt-pack": "present"},
    )
    assert done.returncode == 1
    assert keys == ["test-durations.yml"], keys
    assert "satellite-dispatch-failed pr=#7 head=abc123 workflows=mcp-dxt-pack" in done.stdout
    assert "mcp-dxt-pack.yml exists at the base" in done.stderr
    assert "skip mcp-dxt-pack" not in done.stdout


def test_22888_a_404_with_an_undeterminable_base_check_fails_closed(tmp_path) -> None:
    done, keys = _dispatch_run(
        tmp_path,
        ["ok"],
        satellites=_TWO,
        workflow_errors={"mcp-dxt-pack": _NOT_FOUND},
        base_answers={"mcp-dxt-pack": "gh: Resource not accessible (HTTP 403)"},
    )
    assert done.returncode == 1
    assert keys == ["test-durations.yml"], keys
    assert "workflows=mcp-dxt-pack" in done.stdout
    assert "base check failed for mcp-dxt-pack.yml" in done.stderr
    assert "skip mcp-dxt-pack" not in done.stdout


def test_22885_a_lookup_failing_with_a_403_fails_that_satellite_closed(tmp_path) -> None:
    errors = {"mcp-dxt-pack": "gh: Resource not accessible (HTTP 403)"}
    done, keys = _dispatch_run(tmp_path, ["ok"], satellites=_TWO, workflow_errors=errors)
    assert done.returncode == 1
    assert keys == ["test-durations.yml"], keys
    assert "satellite-dispatch-failed pr=#7 head=abc123 workflows=mcp-dxt-pack" in done.stdout
    assert "HTTP 403" in done.stderr


def test_22885_a_lookup_failing_with_a_persistent_500_fails_after_the_retries(tmp_path) -> None:
    done, keys = _dispatch_run(tmp_path, ["ok"], satellites=_TWO, workflow_errors={"mcp-dxt-pack": "HTTP 500"})
    assert done.returncode == 1
    assert keys == ["test-durations.yml"], keys
    assert "workflows=mcp-dxt-pack" in done.stdout


def test_22885_a_satellite_on_the_default_branch_is_dispatched_as_before(tmp_path) -> None:
    done, keys = _dispatch_run(tmp_path, ["ok"], satellites=_TWO)
    assert done.returncode == 0, done.stderr
    assert keys == ["mcp-dxt-pack.yml", "test-durations.yml"], keys


# --- a landing stack has no pull request: no `push` trigger exists, so the stack is where satellites run (owner rule
# 2026-12-09) ---------------------------------------------------------------------------------------------------------
_STACK = {"PR_NUMBER": "", "IS_STACK": "true", "BASE_REF": "main", "GITHUB_REF_NAME": "stack/1", "HEAD_REF": ""}


def test_a_stack_dispatches_a_release_only_satellite_a_pull_request_into_main_skips(tmp_path) -> None:
    release_only = {"SATELLITES": '["phase_validation"]'}
    (tmp_path / "s").mkdir()
    assert _dispatches(_run(tmp_path, {}, extra={**release_only, "PR_NUMBER": "7"})) == 0
    assert _dispatches(_run(tmp_path / "s", {}, extra={**_STACK, **release_only})) == 1


def test_a_stack_matches_its_runs_by_head_sha_and_never_dispatches_twice(tmp_path) -> None:
    path = ".github/workflows/test-durations.yml"
    seen = {"display_title": "test-durations", "head_sha": "abc123", "conclusion": None, "path": path}
    other = {**seen, "head_sha": "zzz"}
    (tmp_path / "s").mkdir()
    assert _dispatches(_run(tmp_path, {1: [seen]}, extra=_STACK)) == 0
    assert _dispatches(_run(tmp_path / "s", {1: [other]}, extra=_STACK)) == 1


def test_a_stack_never_dispatches_the_train_gate(tmp_path) -> None:
    calls = _run(tmp_path, {}, extra={**_STACK, "SATELLITES": '["train-content-gate"]'})
    assert _dispatches(calls) == 0
