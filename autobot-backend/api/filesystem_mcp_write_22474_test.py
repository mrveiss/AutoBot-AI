# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The filesystem bridge writes only inside the calling chat's own workspace or its temporary folder (#22474).

The workspaces folder lies inside the data directory here, as a deployment may set it. The chat is the one the
request's run token names; the token's validation is replaced by the principal it would give.
"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.filesystem_mcp as fs_mcp
import api.filesystem_mcp_io as fs_io
from constants.path_constants import PATH
from services.mcp_tool_routes import WRITE_REFUSAL
from testkit.agent_terminal_workspace import COMPANY
from utils.workspaces_root import session_workspace_path, workspace_owner


def _settings(monkeypatch, workspaces: str) -> None:
    paths = SimpleNamespace(workspaces_dir=workspaces, resolve=lambda value: Path(value))
    monkeypatch.setattr(fs_io, "config", SimpleNamespace(path=paths))


def _claim(monkeypatch, chat: str | None, company: str = COMPANY) -> None:
    principal = None if chat is None else {"workspace_company": company, "chat_session_id": chat}
    monkeypatch.setattr(fs_io, "run_token_principal", AsyncMock(return_value=principal))


def _folder(workspaces: Path, chat: str) -> Path:
    return Path(session_workspace_path(workspaces, UUID(COMPANY), workspace_owner(chat)))


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """data/{workspaces/<two chats>,secret.txt}, temp/ and other/, a source file in each; the call is chat a's."""
    root = tmp_path.resolve()
    workspaces = root / "data" / "workspaces"
    places = SimpleNamespace(
        root=root,
        data=root / "data",
        workspaces=workspaces,
        ws=_folder(workspaces, "chat-a"),
        theirs=_folder(workspaces, "chat-b"),
        temp=root / "temp",
        other=root / "other",
    )
    for folder in (places.ws, places.theirs, places.temp, places.other):
        folder.mkdir(parents=True)
        (folder / "in.txt").write_text("old", encoding="utf-8")
    places.temp.chmod(0o700)
    (places.data / "secret.txt").write_text("old", encoding="utf-8")
    _claim(monkeypatch, "chat-a")
    monkeypatch.setattr(fs_mcp, "ALLOWED_DIRECTORIES", [f"{root}/"])
    monkeypatch.setattr(fs_mcp, "_EXCLUDED_ROOTS", [places.data])
    monkeypatch.setattr(fs_io, "TEMP_WRITE_DIR", f"{places.temp}/")
    _settings(monkeypatch, str(places.workspaces))
    return places


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(fs_mcp.router, prefix="/api/filesystem")
    app.dependency_overrides[fs_mcp.check_admin_permission] = lambda: True
    with TestClient(app) as test_client:
        yield test_client


def _post(client, tool: str, **body):
    return client.post(f"/api/filesystem/mcp/{tool}", json={key: str(value) for key, value in body.items()})


def _edit(client, path):
    edits = [{"old_text": "old", "new_text": "new"}]
    return client.post("/api/filesystem/mcp/edit_file", json={"path": str(path), "edits": edits})


def _calls(client, place: Path):
    """Each write tool against a target in *place*."""
    return {
        "write_file": _post(client, "write_file", path=place / "new.txt", content="x"),
        "edit_file": _edit(client, place / "in.txt"),
        "create_directory": _post(client, "create_directory", path=place / "made" / "deeper"),
        "move_file": _post(client, "move_file", source=place / "in.txt", destination=place / "moved.txt"),
    }


@pytest.mark.parametrize("place", ["ws", "temp"])
def test_each_write_tool_works_in_a_writable_folder(client, tree, place) -> None:
    results = _calls(client, getattr(tree, place))

    assert {tool: response.status_code for tool, response in results.items()} == dict.fromkeys(results, 200)


@pytest.mark.parametrize("place", ["other", "data", "root", "workspaces", "theirs"])
def test_each_write_tool_is_refused_elsewhere(client, tree, place) -> None:
    folder = getattr(tree, place)
    (folder / "in.txt").write_text("old", encoding="utf-8")

    for tool, response in _calls(client, folder).items():
        assert response.status_code == 403, tool
        assert response.json()["detail"] == WRITE_REFUSAL
    assert (folder / "in.txt").read_text(encoding="utf-8") == "old"
    assert not (folder / "new.txt").exists() and not (folder / "made").exists()


def test_both_ends_of_a_move_must_be_writable(client, tree) -> None:
    out = _post(client, "move_file", source=tree.ws / "in.txt", destination=tree.other / "taken.txt")
    into = _post(client, "move_file", source=tree.other / "in.txt", destination=tree.ws / "taken.txt")

    assert (out.status_code, into.status_code) == (403, 403)
    assert (tree.ws / "in.txt").exists() and (tree.other / "in.txt").exists()


def test_a_writable_folder_is_not_itself_a_target(client, tree) -> None:
    moved = _post(client, "move_file", source=tree.ws, destination=tree.temp / "all")

    assert moved.status_code == 403 and tree.ws.is_dir()


@pytest.mark.parametrize("relative", ["../secret.txt", "a/b/../../../secret.txt", "../../other/new.txt"])
def test_dot_dot_does_not_leave_the_folder(client, tree, relative) -> None:
    assert _post(client, "write_file", path=f"{tree.ws}/{relative}", content="x").status_code == 403


def test_a_link_leading_out_is_followed_and_refused(client, tree) -> None:
    (tree.ws / "file-link").symlink_to(tree.other / "in.txt")
    (tree.ws / "folder-link").symlink_to(tree.other)

    for path in (tree.ws / "file-link", tree.ws / "folder-link" / "new.txt", tree.ws / "folder-link" / "a" / "b.txt"):
        assert _post(client, "write_file", path=path, content="x").status_code == 403, path
    assert (tree.other / "in.txt").read_text(encoding="utf-8") == "old"
    assert sorted(p.name for p in tree.other.iterdir()) == ["in.txt"]


def test_a_target_and_its_folders_need_not_exist_yet(client, tree) -> None:
    assert _post(client, "write_file", path=tree.ws / "a" / "b" / "c.txt", content="x").status_code == 200


@pytest.mark.parametrize("name", [".env", ".git/config"])
def test_the_exclusions_hold_inside_the_workspaces_folder(client, tree, name) -> None:
    assert _post(client, "write_file", path=tree.ws / name, content="x").status_code == 403


@pytest.mark.parametrize("configured", ["", "workspaces", "/", "install", "data"])
def test_an_unusable_workspaces_setting_leaves_only_the_temporary_folder(client, tree, monkeypatch, configured) -> None:
    values = {"install": str(PATH.PROJECT_ROOT), "data": str(tree.data)}
    _settings(monkeypatch, values.get(configured, configured))

    assert _post(client, "write_file", path=tree.ws / "new.txt", content="x").status_code == 403
    assert _post(client, "write_file", path=tree.data / "new.txt", content="x").status_code == 403
    assert _post(client, "write_file", path=tree.temp / "new.txt", content="x").status_code == 200


@pytest.mark.parametrize("configured", ["", "temp", "/", "link"])
def test_an_unusable_temporary_folder_is_not_writable(client, tree, monkeypatch, configured) -> None:
    (tree.root / "link").symlink_to(tree.other)
    values = {"link": str(tree.root / "link")}
    monkeypatch.setattr(fs_io, "TEMP_WRITE_DIR", values.get(configured, configured))

    assert _post(client, "write_file", path=tree.temp / "new.txt", content="x").status_code == 403
    assert _post(client, "write_file", path=tree.other / "new.txt", content="x").status_code == 403


def test_a_chat_reads_its_own_workspace_and_no_other_one(client, tree) -> None:
    assert _post(client, "write_file", path=tree.ws / "new.txt", content="mine").status_code == 200
    assert _post(client, "read_text_file", path=tree.ws / "new.txt").json()["content"] == "mine"
    assert _post(client, "list_directory", path=tree.ws).status_code == 200
    assert _post(client, "read_text_file", path=tree.other / "in.txt").status_code == 200  # reading as before
    for path in (tree.theirs / "in.txt", tree.data / "secret.txt"):
        assert _post(client, "read_text_file", path=path).status_code == 403, path


@pytest.mark.parametrize("name", [".env", ".git/config"])
def test_the_exclusions_hold_for_reading_the_own_workspace(client, tree, name) -> None:
    (tree.ws / name).parent.mkdir(exist_ok=True)
    (tree.ws / name).write_text("x", encoding="utf-8")

    assert _post(client, "read_text_file", path=tree.ws / name).status_code == 403


def test_a_token_names_its_own_chat_and_reaches_no_other_workspace(client, tree, monkeypatch) -> None:
    _claim(monkeypatch, "chat-b")  # a token for another chat cannot be pointed at chat a's folder

    assert _post(client, "read_text_file", path=tree.ws / "in.txt").status_code == 403
    assert _post(client, "write_file", path=tree.ws / "new.txt", content="x").status_code == 403


@pytest.mark.parametrize(("chat", "company"), [(None, COMPANY), ("chat-a", "not-a-company"), ("chat-a", "../..")])
def test_without_a_sound_claim_only_the_temporary_folder_is_writable(client, tree, monkeypatch, chat, company) -> None:
    _claim(monkeypatch, chat, company)

    assert _post(client, "write_file", path=tree.ws / "new.txt", content="x").status_code == 403
    assert _post(client, "read_text_file", path=tree.ws / "in.txt").status_code == 403
    assert _post(client, "write_file", path=tree.temp / "new.txt", content="x").status_code == 200


def test_a_claimed_folder_that_is_a_link_is_refused(client, tree) -> None:
    for name in ("in.txt",):
        (tree.ws / name).unlink()
    tree.ws.rmdir()
    for target in (tree.theirs, tree.other):
        tree.ws.symlink_to(target)
        assert _post(client, "write_file", path=tree.ws / "new.txt", content="x").status_code == 403
        assert not (target / "new.txt").exists()
        tree.ws.unlink()


def test_a_folder_link_is_not_walked_into_another_workspace(client, tree) -> None:
    (tree.ws / "peek").symlink_to(tree.theirs)

    listed = _post(client, "directory_tree", path=tree.ws).json()["tree"]["children"]

    assert [child["name"] for child in listed] == ["in.txt"]


def test_folder_links_that_lead_back_up_end_the_tree(client, tree) -> None:
    for name in ("again", "back"):
        (tree.ws / name).symlink_to(tree.ws)

    listed = _post(client, "directory_tree", path=tree.ws).json()["tree"]["children"]

    assert [(child["name"], child.get("children")) for child in listed] == [
        ("again", []),
        ("back", []),
        ("in.txt", None),
    ]


@pytest.mark.parametrize("chat", ["chat-a", None])
def test_the_allowed_directories_name_the_own_workspace(client, tree, monkeypatch, chat) -> None:
    _claim(monkeypatch, chat)

    listed = client.get("/api/filesystem/mcp/list_allowed_directories").json()

    assert (f"{tree.ws}/" in listed["allowed_directories"]) is (chat is not None)
    assert listed["directory_count"] == len(listed["allowed_directories"])


@pytest.fixture
def nested(tree, monkeypatch):
    """The workspaces folder lies inside the temporary folder, with another chat's workspace beside chat a's."""
    workspaces = tree.temp / "workspaces"
    tree.workspaces, tree.ws, tree.theirs = workspaces, _folder(workspaces, "chat-a"), _folder(workspaces, "chat-b")
    for folder in (tree.ws, tree.theirs):
        folder.mkdir(parents=True)
        (folder / "in.txt").write_text("old", encoding="utf-8")
    _settings(monkeypatch, str(workspaces))
    return tree


@pytest.mark.parametrize("chat", ["chat-a", None])
def test_inside_the_temporary_folder_a_chat_still_writes_only_its_own_workspace(
    client, nested, monkeypatch, chat
) -> None:
    _claim(monkeypatch, chat)

    own = _post(client, "write_file", path=nested.ws / "new.txt", content="x")
    assert own.status_code == (200 if chat else 403)
    for place in (nested.theirs, nested.workspaces):
        for tool, response in _calls(client, place).items():
            assert response.status_code == 403, (tool, place)
    assert (nested.theirs / "in.txt").read_text(encoding="utf-8") == "old"
    assert _post(client, "write_file", path=nested.temp / "new.txt", content="x").status_code == 200


def test_both_ends_of_a_move_stay_out_of_other_workspaces(client, nested) -> None:
    moves = [
        (nested.temp / "in.txt", nested.theirs / "taken.txt"),
        (nested.theirs / "in.txt", nested.temp / "taken.txt"),
        (nested.workspaces.parent / "workspaces", nested.temp / "all"),
    ]
    for source, destination in moves:
        assert _post(client, "move_file", source=source, destination=destination).status_code == 403, source
    assert (nested.theirs / "in.txt").exists() and nested.workspaces.is_dir()


def test_a_folder_around_the_workspaces_folder_is_not_a_write_target(client, tree, monkeypatch) -> None:
    _settings(monkeypatch, str(tree.temp / "outer" / "workspaces"))
    (tree.temp / "outer" / "workspaces").mkdir(parents=True)

    assert _post(client, "move_file", source=tree.temp / "outer", destination=tree.temp / "gone").status_code == 403


@pytest.mark.parametrize("chat", ["chat-a", None])
def test_inside_the_temporary_folder_other_workspaces_are_not_read(client, nested, monkeypatch, chat) -> None:
    _claim(monkeypatch, chat)

    assert _post(client, "read_text_file", path=nested.theirs / "in.txt").status_code == 403
    assert _post(client, "read_text_file", path=nested.ws / "in.txt").status_code == (200 if chat else 403)
    assert _post(client, "read_text_file", path=nested.temp / "in.txt").status_code == 200


def test_under_another_read_root_other_workspaces_are_not_read(client, tree, monkeypatch) -> None:
    workspaces = tree.other / "workspaces"
    own, theirs = _folder(workspaces, "chat-a"), _folder(workspaces, "chat-b")
    for folder in (own, theirs):
        folder.mkdir(parents=True)
        (folder / "in.txt").write_text("old", encoding="utf-8")
    _settings(monkeypatch, str(workspaces))

    assert _post(client, "read_text_file", path=theirs / "in.txt").status_code == 403
    assert _post(client, "read_text_file", path=own / "in.txt").status_code == 200
    assert _post(client, "read_text_file", path=tree.other / "in.txt").status_code == 200


def test_where_both_folders_are_one_other_workspaces_are_not_read(client, tree, monkeypatch) -> None:
    _settings(monkeypatch, str(tree.temp))
    _claim(monkeypatch, None)

    assert _post(client, "read_text_file", path=tree.temp / "in.txt").status_code == 403


def test_a_missing_temporary_folder_is_made_for_the_service_alone(client, tree, monkeypatch) -> None:
    made = tree.root / "scratch"
    monkeypatch.setattr(fs_io, "TEMP_WRITE_DIR", f"{made}/")

    assert _post(client, "write_file", path=made / "new.txt", content="x").status_code == 200
    assert made.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("fault", ["open-to-the-group", "another-owner", "a-file"])
def test_a_temporary_folder_that_is_not_the_services_own_is_not_writable(client, tree, monkeypatch, fault) -> None:
    if fault == "open-to-the-group":
        tree.temp.chmod(0o775)
    elif fault == "another-owner":
        monkeypatch.setattr(fs_io.os, "geteuid", lambda: tree.temp.stat().st_uid + 1)
    else:
        monkeypatch.setattr(fs_io, "TEMP_WRITE_DIR", str(tree.temp / "in.txt"))

    assert _post(client, "write_file", path=tree.temp / "new.txt", content="x").status_code == 403


def test_a_link_into_the_own_workspace_is_named_by_the_tree(client, tree) -> None:
    (tree.ws / "sub").mkdir()
    (tree.ws / "again").symlink_to(tree.ws / "sub")

    listed = _post(client, "directory_tree", path=tree.ws).json()["tree"]["children"]

    assert [child for child in listed if child["name"] == "again"][0]["type"] == "directory"


@pytest.fixture
def around(tree):
    """A folder around another chat's workspace, excluded files and links to both; ``open.txt`` may be seen."""
    (tree.root / "open.txt").write_text("x", encoding="utf-8")
    (tree.root / ".env").write_text("x", encoding="utf-8")
    (tree.root / ".git").mkdir()
    (tree.root / ".git" / "config").write_text("x", encoding="utf-8")
    (tree.other / "file-link").symlink_to(tree.theirs / "in.txt")
    (tree.other / "folder-link").symlink_to(tree.theirs)
    return tree


_HIDDEN = {".env", ".git", "data", "config", "secret.txt", "file-link", "folder-link"}


def _names(node: dict) -> set[str]:
    return {node["name"]}.union(*(_names(child) for child in node.get("children", [])))


def test_a_search_matches_only_what_may_be_read(client, around) -> None:
    body = _post(client, "search_files", path=around.root, pattern="*").json()

    found = {str(Path(match).relative_to(around.root)) for match in body["matches"]}
    assert found == {"open.txt", "temp/in.txt", "other/in.txt"}


def test_a_tree_shows_only_what_may_be_read(client, around) -> None:
    tree = _post(client, "directory_tree", path=around.root).json()["tree"]

    assert _names(tree) & _HIDDEN == set()
    assert {"open.txt", "other", "temp"} <= _names(tree)


@pytest.mark.parametrize("tool", ["list_directory", "list_directory_with_sizes"])
@pytest.mark.parametrize("folder,shown", [("root", {"open.txt", "other", "temp"}), ("other", {"in.txt"})])
def test_a_listing_names_only_what_may_be_read(client, around, tool, folder, shown) -> None:
    path = around.root if folder == "root" else around.other

    body = _post(client, tool, path=path).json()

    names = {e.split(" ", 1)[1] if isinstance(e, str) else e["name"] for e in body["entries"]}
    assert names == shown
