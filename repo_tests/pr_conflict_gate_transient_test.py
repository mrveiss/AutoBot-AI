# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A transient GitHub API error does not turn the conflict gate red (#22977)."""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

import pytest
from repo_tests.pr_conflict_gate_19769_test import OWN_RUN, REPO, FakeApi, _Logged, _pull, gate, gate_api


class _WireApi(gate.GitHubApi):
    """The real client over a scripted wire: the status POST answers from ``script`` (then 201); GETs are a conflict."""

    def __init__(self, script: List[int]) -> None:
        super().__init__("t", REPO)
        self.script, self.posts, self.slept, self.fake = list(script), 0, [], FakeApi([_pull(False, "dirty")])

    def _send(self, method: str, path: str, payload: Any = None) -> Tuple[int, Any, Any]:
        if method == "POST" and "/statuses/" in path:
            self.posts += 1
            return (self.script.pop(0) if self.script else 201), {"message": "x"}, None
        return (*self.fake.request(method, path, payload), None)

    def runs_for_sha(self, sha: str) -> List[Dict[str, Any]]:
        return []

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)


def _sweep(api: _WireApi, monkeypatch: Any) -> Tuple[int, _Logged]:
    logged = _Logged()
    monkeypatch.setattr(gate, "logger", logged)
    monkeypatch.setattr(gate, "UNKNOWN_BACKOFF_SECONDS", 0.0)
    return gate.run(api, "pull_request", "7", "main", OWN_RUN, ""), logged


def test_22977_a_status_post_with_no_answer_then_success_is_published_and_exits_zero(monkeypatch: Any) -> None:
    api = _WireApi([gate_api.NO_RESPONSE_STATUS])
    code, logged = _sweep(api, monkeypatch)
    assert (code, api.posts, logged.errors) == (0, 2, [])


def test_22977_a_status_post_with_no_answer_that_persists_leaves_the_pr_pending_and_exits_zero(
    monkeypatch: Any,
) -> None:
    api = _WireApi([gate_api.NO_RESPONSE_STATUS] * 10**3)
    code, logged = _sweep(api, monkeypatch)
    assert code == 0 and logged.errors == [] and api.posts >= gate_api.TRANSIENT_RETRIES + 1
    assert any("PR #7" in w and "HTTP 0" in w and "no new status" in w for w in logged.warnings)


def test_22977_a_5xx_and_a_429_that_persist_are_not_failures(monkeypatch: Any) -> None:
    for status in (503, 429):
        code, logged = _sweep(_WireApi([status] * 10**3), monkeypatch)
        assert code == 0 and logged.errors == [], status


def test_22977_a_real_status_error_is_still_a_failure(monkeypatch: Any) -> None:
    for status in (403, 422):
        api = _WireApi([status])
        code, logged = _sweep(api, monkeypatch)
        assert (code, api.posts) == (1, 1) and len(logged.errors) == 1, status


def test_22977_a_transient_pr_listing_failure_is_a_warning_a_real_one_is_not(monkeypatch: Any) -> None:
    class _Listing(_WireApi):
        def _send(self, method: str, path: str, payload: Any = None) -> Tuple[int, Any, Any]:
            return self.script[0], {"message": "x"}, None

    logged = _Logged()
    monkeypatch.setattr(gate, "logger", logged)
    assert gate.run(_Listing([503]), "schedule", "", "main", OWN_RUN, "") == 0
    with pytest.raises(gate.GateError):
        gate.run(_Listing([403]), "schedule", "", "main", OWN_RUN, "")
