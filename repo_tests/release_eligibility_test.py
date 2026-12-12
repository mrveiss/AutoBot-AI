# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Release promotion refuses a main SHA whose `release-eligible` status is not success (#22979); fails closed."""

import importlib.util

import pytest
import yaml
from repo_tests._paths import repo_root

SCRIPT = repo_root() / "pipeline-scripts" / "release_eligibility.py"
SYNC = repo_root() / ".github" / "workflows" / "sync-main-to-release.yml"
OLD, NEW = "2026-11-01T00:00:00Z", "2026-12-20T00:00:00Z"


@pytest.fixture(scope="module")
def mod():
    import sys

    sys.path.insert(0, str(SCRIPT.parent))
    spec = importlib.util.spec_from_file_location("release_eligibility", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def _cutover_set(mod, monkeypatch):
    """OLD < cutover < NEW; the module reads the repo variable once at import."""
    monkeypatch.setattr(mod, "CUTOVER", "2026-12-01T00:00:00Z")


class FakeApi:
    def __init__(self, statuses=(), date=OLD, runs=()):
        self._statuses, self._date, self._runs = list(statuses), date, list(runs)

    def commit_statuses(self, sha):
        return self._statuses

    def commit_date(self, sha):
        return self._date

    def runs_for_sha(self, sha):
        return self._runs


def _status(state, desc="d", context="release-eligible"):
    return {"context": context, "state": state, "description": desc}


GREEN_CI = [{"path": ".github/workflows/ci.yml@refs/heads/main", "conclusion": "success"}]


def test_a_tip_match_status_is_promotable(mod):
    ok, why = mod.check(FakeApi([_status("success", "tree verified by stack run 7")]), "a" * 40)
    assert ok and "stack run 7" in why


def test_a_full_run_status_is_promotable(mod):
    assert mod.check(FakeApi([_status("success", "full run")]), "a" * 40)[0]


def test_an_intermediate_status_is_refused(mod):
    msg = "intermediate of stack run 7: tree not tested on its own"
    ok, why = mod.check(FakeApi([_status("failure", msg)]), "a" * 40)
    assert not ok and "intermediate" in why


def test_the_newest_release_eligible_status_wins(mod):
    assert not mod.check(FakeApi([_status("failure"), _status("success")]), "a" * 40)[0]


def test_other_contexts_are_not_the_release_eligible_status(mod):
    assert not mod.check(FakeApi([_status("success", context="ci")], date=NEW, runs=GREEN_CI), "a" * 40)[0]


def test_a_missing_status_on_a_post_cutover_sha_is_refused(mod):
    assert not mod.check(FakeApi(date=NEW, runs=GREEN_CI), "a" * 40)[0]


def test_a_missing_status_on_a_legacy_sha_needs_every_ci_run_green(mod):
    assert mod.check(FakeApi(date=OLD, runs=GREEN_CI), "a" * 40)[0]
    red = GREEN_CI + [{"path": ".github/workflows/ci.yml@refs/heads/main", "conclusion": "failure"}]
    assert not mod.check(FakeApi(date=OLD, runs=red), "a" * 40)[0]
    assert not mod.check(FakeApi(date=OLD, runs=[]), "a" * 40)[0]


def test_an_unreadable_api_refuses_with_exit_2(mod, monkeypatch):
    class Broken:
        def commit_statuses(self, sha):
            raise mod.WatchdogError("boom")

    monkeypatch.setattr(mod, "build_api", lambda: Broken())
    assert mod.main(["--sha", "a" * 40]) == 2


def test_the_sync_workflow_runs_the_check_before_the_push():
    steps = yaml.safe_load(SYNC.read_text(encoding="utf-8"))["jobs"]["sync"]["steps"]
    names = [s.get("name", "") for s in steps]
    gate = next(i for i, s in enumerate(steps) if "release_eligibility.py" in s.get("run", ""))
    push = next(i for i, s in enumerate(steps) if s.get("id") == "sync")
    assert gate < push and "Refuse a main tip" in names[gate]


def test_the_sync_workflow_also_checks_the_head_of_an_open_main_headed_release_pr():
    steps = yaml.safe_load(SYNC.read_text(encoding="utf-8"))["jobs"]["sync"]["steps"]
    run = next(s["run"] for s in steps if "Refuse a main tip" in s.get("name", ""))
    assert "--with-open-release-pr-heads" in run, "the checked tip AND each open PR head, looked up by the script"
    assert "gh api" not in run, "the PR lookup lives in the script (#16246)"


def test_an_unset_cutover_falls_back_to_the_legacy_rule_for_every_sha(mod, monkeypatch):
    monkeypatch.setattr(mod, "CUTOVER", "")
    assert mod.check(FakeApi(date=NEW, runs=GREEN_CI), "a" * 40)[0]
    red = GREEN_CI + [{"path": ".github/workflows/ci.yml@refs/heads/main", "conclusion": "failure"}]
    assert not mod.check(FakeApi(date=NEW, runs=red), "a" * 40)[0]
    assert not mod.check(FakeApi(date=NEW), "a" * 40)[0]


def test_no_cutover_date_is_hardcoded_and_the_sync_step_passes_the_repo_variable():
    assert "2026-12-10" not in SCRIPT.read_text(encoding="utf-8")
    steps = yaml.safe_load(SYNC.read_text(encoding="utf-8"))["jobs"]["sync"]["steps"]
    gate = next(s for s in steps if "release_eligibility.py" in s.get("run", ""))
    assert gate["env"]["RELEASE_ELIGIBLE_CUTOVER"] == "${{ vars.RELEASE_ELIGIBLE_CUTOVER }}"


_PAGE = 100  # github_api.COMMIT_STATUS_PAGE


def _paged_api(mod, pages):
    """A GitHubApi whose statuses endpoint serves `pages` (page number -> body), recording the pages asked for."""
    asked = []

    def request(method, path, *args):
        page = int(path.rsplit("page=", 1)[1])
        asked.append(page)
        return pages.get(page, (404, "no such page"))

    api = object.__new__(mod.GitHubApi)
    api.repository = "o/r"
    api.request = request
    return api, asked


def test_a_verdict_on_a_later_status_page_is_found(mod):
    noise = [{"context": "other", "state": "success"}] * _PAGE
    verdict = [_status("success", "tree verified by stack run 9")]
    api, asked = _paged_api(mod, {1: (200, noise), 2: (200, verdict)})
    assert mod.check(api, "a" * 40) == (True, "release-eligible success: tree verified by stack run 9")
    assert asked == [1, 2]


def test_an_unreadable_status_page_is_an_error_not_an_absent_verdict(mod):
    noise = [{"context": "other", "state": "success"}] * _PAGE
    api, _ = _paged_api(mod, {1: (200, noise), 2: (500, "boom")})
    with pytest.raises(mod.WatchdogError):
        mod.check(api, "a" * 40)


def test_only_main_headed_open_release_prs_are_looked_up(mod):
    class Api:
        repository = "owner/repo"

        def open_pull_requests(self, base):
            assert base == "release"
            return [
                {"head": {"label": "owner:main", "sha": "a" * 40}},
                {"head": {"label": "fork:main", "sha": "b" * 40}},
                {"head": {"label": "owner:release-sync-release", "sha": "c" * 40}},
            ]

    assert mod.open_release_pr_heads(Api()) == ["a" * 40]
