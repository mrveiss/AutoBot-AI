# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""scripts/lib/retry.sh: retry_transient retries only a failure whose output is transient, within a bound (#22803)."""

from __future__ import annotations

import re
import subprocess

from repo_tests._paths import repo_root

_LIB = repo_root() / "scripts" / "lib" / "retry.sh"
_TRANSIENT = "HTTP 5[0-9]{2}"


def _run(
    tmp_path, answers: list[tuple[int, str]], attempts: int = 3, landed_body: str = ""
) -> tuple[subprocess.CompletedProcess, int]:
    """Run retry_transient over a command whose n-th call exits and prints answers[n] (the last repeats).

    Each answer is (exit code, text); the text goes to stderr, with `out:` lines going to stdout."""
    lines = [f"{code}|{text}" for code, text in answers]
    (tmp_path / "answers").write_text("\n".join(lines) + "\n", encoding="utf-8")
    cmd = tmp_path / "cmd.sh"
    cmd.write_text(
        f"""#!/bin/bash
echo x >> {tmp_path}/calls
n=$(wc -l < {tmp_path}/calls)
line=$(sed -n "${{n}}p" {tmp_path}/answers); [ -n "$line" ] || line=$(tail -n 1 {tmp_path}/answers)
code=${{line%%|*}}; text=${{line#*|}}
case "$text" in out:*) echo "${{text#out:}}" ;; *) echo "$text" >&2 ;; esac
exit "$code"
""",
        encoding="utf-8",
    )
    cmd.chmod(0o755)
    call = f'retry_transient {attempts} 0 "{_TRANSIENT}" "{cmd}"'
    if landed_body:
        call = f"RETRY_LANDED_FN=landed {call}"
    define = f"landed() {{ {landed_body}; }}; " if landed_body else ""
    script = f'set -euo pipefail; source "{_LIB}"; {define}rc=0; {call} || rc=$?; exit $rc'
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, cwd=tmp_path, check=False)
    calls = len((tmp_path / "calls").read_text(encoding="utf-8").splitlines())
    return done, calls


def test_a_transient_failure_then_success_is_retried_and_passes(tmp_path) -> None:
    done, calls = _run(tmp_path, [(1, "HTTP 502"), (0, "out:fine")])
    assert (done.returncode, calls, done.stdout.strip()) == (0, 2, "fine")


def test_a_non_matching_failure_returns_at_once_without_a_retry(tmp_path) -> None:
    done, calls = _run(tmp_path, [(1, "HTTP 422"), (0, "out:fine")])
    assert (done.returncode, calls) == (1, 1)
    assert "HTTP 422" in done.stderr


def test_a_persistent_transient_failure_stops_at_the_attempt_bound(tmp_path) -> None:
    done, calls = _run(tmp_path, [(1, "HTTP 500")], attempts=4)
    assert (done.returncode, calls) == (1, 4)


def test_a_landed_fn_that_cannot_tell_stops_the_retry_and_keeps_the_attempts_status(tmp_path) -> None:
    """RETRY_LANDED_FN exit 2 means "cannot tell": no repeat (it could duplicate), and the status is the attempt's, not 2."""
    done, calls = _run(tmp_path, [(7, "HTTP 503"), (0, "out:fine")], landed_body="return 2")
    assert (done.returncode, calls) == (7, 1)
    assert "HTTP 503" in done.stderr


def test_a_landed_fn_that_says_not_landed_still_repeats(tmp_path) -> None:
    """Contrast to the exit-2 case: a 1 ("not in place") repeats the attempt."""
    done, calls = _run(tmp_path, [(7, "HTTP 503"), (0, "out:fine")], landed_body="return 1")
    assert (done.returncode, calls) == (0, 2)


def test_the_final_exit_code_passes_through(tmp_path) -> None:
    done, calls = _run(tmp_path, [(7, "HTTP 503")], attempts=2)
    assert (done.returncode, calls) == (7, 2)


def test_a_non_matching_exit_code_passes_through(tmp_path) -> None:
    done, calls = _run(tmp_path, [(9, "no such thing")], attempts=2)
    assert (done.returncode, calls) == (9, 1)


_CANCEL_RUN_ACTION = _LIB  # #22828: the pattern lives in retry.sh as GH_TRANSIENT_ERE, not in the cancel-run action


def _cancel_run_transient_ere() -> str:
    """GH_TRANSIENT_ERE, read from scripts/lib/retry.sh as text (not executed).

    The first `GH_TRANSIENT_ERE='...'` line seeds it; each `GH_TRANSIENT_ERE="${GH_TRANSIENT_ERE}|..."` line
    appends. The constructs used (alternation, groups, `{n}`, `?`) mean the same in POSIX ERE and Python `re`."""
    ere = ""
    for line in _CANCEL_RUN_ACTION.read_text(encoding="utf-8").splitlines():
        seed = re.match(r"GH_TRANSIENT_ERE='(.*)'\s*$", line)
        extra = re.match(r'GH_TRANSIENT_ERE="\$\{GH_TRANSIENT_ERE\}(\|.*)"\s*$', line)
        if seed:
            ere = seed.group(1)
        elif extra:
            ere += extra.group(1)
    return ere


def _top_level_alternatives(ere: str) -> list[str]:
    """Split an ERE on `|` outside any `(...)` group, so `HTTP (5[0-9]{2}|429)` stays one alternative."""
    parts, depth, start = [], 0, 0
    for i, ch in enumerate(ere):
        depth += (ch == "(") - (ch == ")")
        if ch == "|" and depth == 0:
            parts.append(ere[start:i])
            start = i + 1
    return [*parts, ere[start:]]


_TRANSIENT_SAMPLES = (
    "HTTP 502",
    "HTTP 429",
    "You have exceeded a secondary rate limit",
    "dial tcp: i/o timeout",
    "request timed out",
    "connection reset by peer",
    "connection refused",
    "unexpected EOF",
    'Get "https://api.github.com/repos/x/y": EOF',
    "TLS handshake timeout",
    "remote error: tls: internal error",
    "Temporary failure in name resolution",
    "could not resolve host: api.github.com",
    "error connecting to api.github.com",
    "dial tcp: lookup api.github.com: no such host",
    "server misbehaving",
    "context deadline exceeded",
)


def test_issue_22803_cancel_run_retries_gh_connectivity_errors_as_transient() -> None:
    ere = _cancel_run_transient_ere()
    assert ere
    for text in _TRANSIENT_SAMPLES:
        assert re.search(ere, text), text
    # A bare EOF or TLS in a title or body (gh prints stdout too) is not a network failure.
    for text in ("HTTP 404: Not Found", "HTTP 403", "fix(ci): EOF and TLS handling in the heredoc"):
        assert not re.search(ere, text), text


def test_issue_22803_every_cancel_run_transient_alternative_has_a_matching_sample() -> None:
    alternatives = _top_level_alternatives(_cancel_run_transient_ere())
    assert len(alternatives) >= 12
    for alt in alternatives:
        assert any(re.search(alt, text) for text in _TRANSIENT_SAMPLES), f"no sample matches {alt!r}"


def _gh_retry_script(tmp_path, stderr: str, attempts: int = 3) -> tuple[subprocess.CompletedProcess, int]:
    """Run retry_gh against a fake `gh` that always fails with *stderr*; returns the result and the call count."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(f"#!/bin/bash\necho x >> {tmp_path}/calls\necho '{stderr}' >&2\nexit 1\n", encoding="utf-8")
    gh.chmod(0o755)
    script = f'source "{_LIB}"; rc=0; retry_gh issue view 1 || rc=$?; exit $rc'
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "GH_RETRY_ATTEMPTS": str(attempts), "GH_RETRY_BACKOFF_SECONDS": "0"}
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, check=False)
    calls = len((tmp_path / "calls").read_text(encoding="utf-8").splitlines())
    return done, calls


def test_issue_22968_a_spent_installation_quota_is_not_retried_and_reads_as_rate_limited(tmp_path) -> None:
    done, calls = _gh_retry_script(tmp_path, "gh: API rate limit exceeded for installation")
    assert (done.returncode, calls) == (1, 1)
    assert "::error title=rate limited::" in done.stderr
    assert "not a code failure" in done.stderr


def test_issue_22968_the_graphql_wording_of_a_spent_quota_is_not_retried(tmp_path) -> None:
    done, calls = _gh_retry_script(tmp_path, "GraphQL: API rate limit already exceeded for user ID 1.")
    assert (done.returncode, calls) == (1, 1)
    assert "title=rate limited" in done.stderr


def test_issue_22968_a_secondary_rate_limit_is_still_retried_to_the_bound(tmp_path) -> None:
    done, calls = _gh_retry_script(tmp_path, "You have exceeded a secondary rate limit")
    assert (done.returncode, calls) == (1, 3)
    assert "title=rate limited" not in done.stderr


def test_issue_22968_a_plain_failure_carries_no_rate_limited_line(tmp_path) -> None:
    done, calls = _gh_retry_script(tmp_path, "could not find issue")
    assert (done.returncode, calls) == (1, 1)
    assert "title=rate limited" not in done.stderr
