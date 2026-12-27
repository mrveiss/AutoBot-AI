# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every git resource the list route offers can be read and subscribed to (#23956)."""

import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import git_mcp
from api.git_resource_address import GitResourceAddress
from autobot_shared.paths import scrubbed_git_env

_WHO = ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false")


def _git(folder: Path, *command: str) -> None:
    subprocess.run(  # nosec B603 B607  # fixed commands on a repository this test made
        ["git", *command], cwd=folder, check=True, capture_output=True, env=scrubbed_git_env()
    )


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    """A repository whose own path holds a slash-separated "branch", with a branch that holds one too."""
    folder = tmp_path / "my branch" / "commit" / "repo"
    folder.mkdir(parents=True)
    for command in (
        ["init", "-q", "-b", "main"],
        [*_WHO, "commit", "-q", "--allow-empty", "-m", "first one"],
        ["branch", "feature/one"],
        ["branch", "in-a-worktree"],
        ["branch", "fix/#12+a=b"],
        ["worktree", "add", "-q", str(tmp_path / "second"), "in-a-worktree"],
    ):
        _git(folder, *command)
    return folder


@pytest.fixture
def client(repository: Path, monkeypatch) -> TestClient:
    monkeypatch.setattr(git_mcp, "DEFAULT_REPO_PATH", str(repository))
    monkeypatch.setattr(git_mcp, "ALLOWED_REPOSITORIES", [str(repository)])
    monkeypatch.setattr(git_mcp._rate_limiter, "acquire_window", AsyncMock(return_value=True))
    app = FastAPI()
    app.include_router(git_mcp.router)
    app.dependency_overrides[git_mcp.check_admin_permission] = lambda: True
    return TestClient(app)


def _listed(client: TestClient) -> list[str]:
    return [resource["uri"] for resource in client.get("/mcp/resources").json()["resources"]]


def test_the_list_holds_the_commit_and_every_local_branch(client: TestClient, repository: Path) -> None:
    named = [(address.kind, address.identifier) for address in map(GitResourceAddress.parse, _listed(client))]
    assert [identifier for kind, identifier in named if kind == "branch"] == [
        "feature/one",
        "fix/#12+a=b",
        "in-a-worktree",
        "main",
    ]
    assert [kind for kind, _identifier in named].count("commit") == 1


def test_a_detached_head_is_not_offered_as_a_branch(client: TestClient, repository: Path) -> None:
    _git(repository, "checkout", "-q", "--detach")
    assert all("detached" not in uri for uri in _listed(client))


def test_every_listed_address_can_be_read(client: TestClient) -> None:
    listed = _listed(client)
    assert listed
    for uri in listed:
        answer = client.post("/mcp/resources/read", json={"uri": uri})
        assert answer.status_code == 200, (uri, answer.text)
        assert "first one" in answer.json()["content"]


def test_every_listed_address_can_be_subscribed_to_and_left(client: TestClient, monkeypatch) -> None:
    from services import mcp_subscription_manager

    manager = AsyncMock()
    monkeypatch.setattr(mcp_subscription_manager, "get_mcp_subscription_manager", lambda: manager)
    for uri in _listed(client):
        for route in ("subscribe", "unsubscribe"):
            answer = client.post(f"/mcp/resources/{route}", json={"uri": uri, "session_id": "session-1"})
            assert answer.status_code == 200, (route, uri, answer.text)


@pytest.mark.parametrize("route", ["read", "subscribe", "unsubscribe"])
def test_a_branch_name_cannot_be_an_option_or_another_revision(
    client: TestClient, repository: Path, route: str
) -> None:
    written = repository.parent / "written"
    for name in (f"--output={written}", "-p", "main:file", "main..feature/one", "main~1", "ma\0in", "main;ls"):
        body = {"uri": str(GitResourceAddress(str(repository), "branch", name)), "session_id": "session-1"}
        assert client.post(f"/mcp/resources/{route}", json=body).status_code == 400, name
    assert not written.exists()


def test_a_tag_of_the_same_name_does_not_stand_in_for_the_branch(client: TestClient, repository: Path) -> None:
    _git(repository, *_WHO, "commit", "-q", "--allow-empty", "-m", "second one")
    _git(repository, "tag", "main", "HEAD~1")
    body = {"uri": str(GitResourceAddress(str(repository), "branch", "main"))}
    assert "second one" in client.post("/mcp/resources/read", json=body).json()["content"]


@pytest.mark.parametrize("route", ["read", "subscribe", "unsubscribe"])
def test_a_repository_outside_the_allow_list_is_refused(client: TestClient, repository: Path, route: str) -> None:
    for outside in (str(repository.parent.parent), f"{repository}/../../..", "/etc"):
        body = {"uri": str(GitResourceAddress(outside, "branch", "main")), "session_id": "session-1"}
        assert client.post(f"/mcp/resources/{route}", json=body).status_code == 403, outside


@pytest.mark.parametrize("route", ["read", "subscribe", "unsubscribe"])
@pytest.mark.parametrize(
    "uri", ["http://x/commit/1", "git://", "git:///repo", "git:///repo/tag/v1", "git:///repo/commit/"]
)
def test_an_address_of_another_form_is_a_bad_request(client: TestClient, route: str, uri: str) -> None:
    assert client.post(f"/mcp/resources/{route}", json={"uri": uri, "session_id": "session-1"}).status_code == 400


@pytest.mark.parametrize(
    "address",
    [
        GitResourceAddress("/srv/a repo/branch/x", "branch", "feature/a%2Fb"),
        GitResourceAddress("/srv/repo", "diff", "main..feature/one"),
        GitResourceAddress("/srv/repo#1?", "commit", "abc1234"),
    ],
    ids=str,
)
def test_an_address_survives_the_round_trip(address: GitResourceAddress) -> None:
    assert GitResourceAddress.parse(str(address)) == address
