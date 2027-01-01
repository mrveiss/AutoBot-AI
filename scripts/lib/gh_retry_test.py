# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``run_gh`` retries a transient ``gh`` failure, and only that (#22830). Fakes stand in for ``gh``; nothing is run."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "pipeline-scripts"))

import audit_issue_lookup as lookup  # noqa: E402
import gh_retry  # noqa: E402
from gh_retry import is_transient_gh_failure, run_gh  # noqa: E402

_TRANSIENT = "HTTP 502: Bad Gateway (https://api.github.com/graphql)"
_PERMANENT = "HTTP 404: Not Found (https://api.github.com/repos/x/y)"


class _Gh:
    """A fake ``subprocess.run`` for ``gh``: each call pops the next scripted outcome (stderr to fail with, or None)."""

    def __init__(self, *outcomes: str | None) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **_kwargs):  # type: ignore[no-untyped-def]
        self.calls.append(cmd)
        stderr = self.outcomes.pop(0)
        if stderr is not None:
            raise subprocess.CalledProcessError(1, cmd, "", stderr)
        return subprocess.CompletedProcess(cmd, 0, "ok", "")


def _run(fake: _Gh, **kwargs):  # type: ignore[no-untyped-def]
    return run_gh(["issue", "view", "1"], attempts=3, backoff=0, runner=fake, sleep=lambda _s: None, **kwargs)


def test_the_pattern_is_read_from_retry_sh_and_matches_what_the_shell_matches() -> None:
    assert gh_retry.RETRY_LIB.name == "retry.sh"
    transient = (
        _TRANSIENT,
        "HTTP 429",
        "You have exceeded a secondary rate limit",
        "dial tcp: no such host",
        "connection reset by peer",
    )
    for text in transient:
        assert is_transient_gh_failure(text), text
    for text in (_PERMANENT, "HTTP 403: Forbidden", "could not find issue"):
        assert not is_transient_gh_failure(text), text


def test_issue_22968_a_spent_primary_quota_is_not_transient_and_is_not_retried(capsys) -> None:  # type: ignore[no-untyped-def]
    quota = "gh: API rate limit exceeded for installation"
    assert not is_transient_gh_failure(quota)
    assert gh_retry.is_rate_limited_gh_failure(quota)
    assert gh_retry.is_rate_limited_gh_failure("GraphQL: API rate limit already exceeded for user ID 1.")
    assert not gh_retry.is_rate_limited_gh_failure(_TRANSIENT)
    fake = _Gh(quota, None)
    with pytest.raises(subprocess.CalledProcessError):
        _run(fake)
    assert len(fake.calls) == 1
    assert "::error title=rate limited::" in capsys.readouterr().err


def test_a_transient_failure_is_retried_until_it_succeeds() -> None:
    fake = _Gh(_TRANSIENT, _TRANSIENT, None)
    assert _run(fake).stdout == "ok"
    assert len(fake.calls) == 3
    assert fake.calls[0] == ["gh", "issue", "view", "1"]


def test_a_transient_failure_that_never_clears_stops_at_the_attempt_limit() -> None:
    fake = _Gh(_TRANSIENT, _TRANSIENT, _TRANSIENT)
    with pytest.raises(subprocess.CalledProcessError):
        _run(fake)
    assert len(fake.calls) == 3


def test_a_non_transient_failure_is_not_retried() -> None:
    fake = _Gh(_PERMANENT, None)
    with pytest.raises(subprocess.CalledProcessError) as raised:
        _run(fake)
    assert len(fake.calls) == 1
    assert _PERMANENT in raised.value.stderr


def test_check_false_returns_the_failure_instead_of_raising() -> None:
    result = _run(_Gh(_PERMANENT), check=False)
    assert result.returncode == 1
    assert _PERMANENT in result.stderr


def test_a_landed_check_that_finds_the_effect_stops_the_repeat() -> None:
    fake, asked = _Gh(_TRANSIENT, None), []
    result = _run(fake, landed=lambda: asked.append(1) or True)
    assert result.returncode == 0
    assert len(fake.calls) == 1, "the create was repeated although it had landed"
    assert asked == [1]


def test_a_landed_check_that_finds_nothing_repeats() -> None:
    fake = _Gh(_TRANSIENT, None)
    assert _run(fake, landed=lambda: False).stdout == "ok"
    assert len(fake.calls) == 2


def test_a_failed_landed_check_stops_with_the_attempts_failure() -> None:
    def cannot_tell() -> bool:
        raise lookup.TrackerLookupError("search failed")

    fake = _Gh(_TRANSIENT, None)
    with pytest.raises(subprocess.CalledProcessError) as raised:
        _run(fake, landed=cannot_tell)
    assert len(fake.calls) == 1, "a repeat was made although the landed check could not tell"
    assert _TRANSIENT in raised.value.stderr


def _create_fake(listing: list[dict], creates: list[str | None]):  # type: ignore[no-untyped-def]
    """A ``subprocess.run`` that answers `issue list` with *listing* and `issue create` from *creates*."""
    seen: list[list[str]] = []

    def fake(cmd, **_kwargs):  # type: ignore[no-untyped-def]
        seen.append(cmd)
        if cmd[2] == "list":
            if listing is None:
                raise subprocess.CalledProcessError(1, cmd, "", _PERMANENT)
            return subprocess.CompletedProcess(cmd, 0, json.dumps(listing), "")
        stderr = creates.pop(0)
        if stderr is not None:
            raise subprocess.CalledProcessError(1, cmd, "", stderr)
        return subprocess.CompletedProcess(cmd, 0, "https://github.com/o/r/issues/77\n", "")

    return fake, seen


def _create(monkeypatch: pytest.MonkeyPatch, fake) -> int | None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setenv("GH_RETRY_BACKOFF_SECONDS", "0")
    return lookup.create_issue_once(["--title", "t1"], "t1")


def test_a_lost_create_reply_does_not_file_a_second_issue(monkeypatch: pytest.MonkeyPatch) -> None:
    fake, seen = _create_fake([{"number": 41, "title": "t1"}], [_TRANSIENT])
    assert _create(monkeypatch, fake) == 41
    assert [c[2] for c in seen].count("create") == 1


def test_a_create_that_did_not_land_is_repeated(monkeypatch: pytest.MonkeyPatch) -> None:
    fake, seen = _create_fake([{"number": 5, "title": "other"}], [_TRANSIENT, None])
    assert _create(monkeypatch, fake) == 77
    assert [c[2] for c in seen].count("create") == 2


def test_a_failed_existence_check_stops_the_create(monkeypatch: pytest.MonkeyPatch) -> None:
    fake, seen = _create_fake(None, [_TRANSIENT, None])  # type: ignore[arg-type]
    with pytest.raises(subprocess.CalledProcessError):
        _create(monkeypatch, fake)
    assert [c[2] for c in seen].count("create") == 1


def test_a_missing_pattern_file_surfaces_the_original_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(gh_retry, "RETRY_LIB", tmp_path / "absent.sh")
    gh_retry.transient_pattern.cache_clear()
    gh_retry.rate_limited_pattern.cache_clear()
    try:
        fake = _Gh(_TRANSIENT, None)
        with pytest.raises(subprocess.CalledProcessError) as raised:
            _run(fake)
        assert len(fake.calls) == 1, "a retry was made with no pattern to judge it by"
        assert _TRANSIENT in raised.value.stderr
    finally:
        gh_retry.transient_pattern.cache_clear()
        gh_retry.rate_limited_pattern.cache_clear()


def test_the_retry_variables_are_read_per_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GH_RETRY_ATTEMPTS", "2")
    monkeypatch.setenv("GH_RETRY_BACKOFF_SECONDS", "0")
    fake = _Gh(_TRANSIENT, _TRANSIENT, _TRANSIENT)
    with pytest.raises(subprocess.CalledProcessError):
        run_gh(["issue", "view", "1"], runner=fake, sleep=lambda _s: None)
    assert len(fake.calls) == 2


def test_a_bad_retry_variable_falls_back_to_the_shell_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GH_RETRY_ATTEMPTS", "lots")
    monkeypatch.setenv("GH_RETRY_BACKOFF_SECONDS", "soon")
    fake, pauses = _Gh(*([_TRANSIENT] * 5)), []
    with pytest.raises(subprocess.CalledProcessError):
        run_gh(["issue", "view", "1"], runner=fake, sleep=pauses.append)
    assert len(fake.calls) == gh_retry.DEFAULT_ATTEMPTS == 5
    assert pauses[0] == gh_retry.DEFAULT_BACKOFF_SECONDS == 5.0


@pytest.mark.parametrize("backoff", ["inf", "nan", "-3"])
def test_a_non_finite_or_negative_backoff_falls_back_to_the_shell_default(
    monkeypatch: pytest.MonkeyPatch, backoff: str
) -> None:
    """`inf` would hang the wait between attempts; `nan` and a negative wait are not waits either."""
    monkeypatch.setenv("GH_RETRY_BACKOFF_SECONDS", backoff)
    fake, pauses = _Gh(_TRANSIENT, None), []
    run_gh(["issue", "view", "1"], runner=fake, sleep=pauses.append)
    assert pauses == [gh_retry.DEFAULT_BACKOFF_SECONDS]
