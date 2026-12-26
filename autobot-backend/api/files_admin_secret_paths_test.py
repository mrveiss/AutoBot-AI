# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM admin file browser never lists, reads or downloads secret material (#23641)."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import files, files_admin_paths, files_admin_raw
from autobot_shared.ssot_config import PathConfig

_SECRETS = (
    ".env",
    ".env.local",
    "prod.env",
    "server.key",
    "server.pem",
    "server.pem.bak",
    "tls.key~",
    ".env~",
    "server.der",
    "server.p8",
    "deploy.ppk",
    "secrets.key",
    "id_rsa",
    "id_ed25519",
    "credentials.json",
    "credentials2.json",
    "data/secrets/blob.bin",
    "service-keys/main-backend.txt",
)


@pytest.fixture
def root(tmp_path, monkeypatch):
    allowed = tmp_path / "root"
    allowed.mkdir()
    monkeypatch.setattr(files_admin_paths, "_admin_roots", lambda: [str(allowed)])
    return allowed


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(files.router, prefix="/files")
    app.include_router(files_admin_raw.router, prefix="/files")
    app.dependency_overrides[files.check_admin_permission] = lambda: True
    app.dependency_overrides[files_admin_raw.check_admin_permission] = lambda: True
    return TestClient(app, raise_server_exceptions=False)


def _write(root, relative):
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("value", encoding="utf-8")
    return target


def _listed(client, directory):
    return [f["name"] for f in client.get("/files", params={"path": str(directory)}).json()["files"]]


@pytest.mark.parametrize("relative", _SECRETS)
@pytest.mark.parametrize("route", ["/files/read", "/files/raw"])
def test_a_secret_file_is_refused(client, root, route, relative):
    target = _write(root, relative)
    assert client.get(route, params={"path": str(target)}).status_code == 400


@pytest.mark.parametrize("relative", _SECRETS)
def test_a_secret_entry_is_not_listed(client, root, relative):
    target = _write(root, relative)
    top = relative.split("/")[-2 if "/" in relative else -1]
    parent = target.parent.parent if "/" in relative else target.parent
    assert top not in _listed(client, parent)


@pytest.mark.parametrize("directory", ["data/secrets", "service-keys"])
def test_a_secret_directory_cannot_be_listed(client, root, directory):
    (root / directory).mkdir(parents=True)
    assert client.get("/files", params={"path": str(root / directory)}).status_code == 400


@pytest.mark.parametrize("route", ["/files/read", "/files/raw"])
def test_an_ordinary_file_is_still_served(client, root, route):
    target = _write(root, "notes.txt")
    assert client.get(route, params={"path": str(target)}).status_code == 200
    assert _listed(client, root) == ["notes.txt"]


@pytest.mark.parametrize("name", ["server.crt", "ca.cer", "server.crt.bak"])
def test_a_public_certificate_is_still_served(client, root, name):
    """Public certificates and their copies are not secrets (#23641); ``.der`` may hold a key, so it is refused."""
    target = _write(root, name)
    for route in ("/files/read", "/files/raw"):
        assert client.get(route, params={"path": str(target)}).status_code == 200
    assert _listed(client, root) == [name]


@pytest.mark.parametrize(("link", "destination"), [("notes.txt", ".env"), (".env", "notes.txt")])
def test_a_link_to_or_named_as_a_secret_is_refused(client, root, link, destination):
    _write(root, destination)
    (root / link).symlink_to(root / destination)
    for route in ("/files/read", "/files/raw"):
        assert client.get(route, params={"path": str(root / link)}).status_code == 400
    assert link not in _listed(client, root)


def _link_directory(root, link):
    _write(root, "ordinary/config")
    (root / link).symlink_to(root / "ordinary", target_is_directory=True)


@pytest.mark.parametrize("asked", [".kube/config", "%2Ekube/config"])
@pytest.mark.parametrize("route", ["/files/read", "/files/raw"])
def test_a_file_under_a_linked_secret_directory_is_refused(client, root, route, asked):
    """``.kube/config`` is a credential file by its directory, also when ``.kube`` is a link (#23641)."""
    _link_directory(root, ".kube")
    assert client.get(route, params={"path": f"{root}/{asked}"}).status_code == 400


def test_a_linked_secret_directory_is_not_listed(client, root):
    _link_directory(root, ".kube")
    assert _listed(client, root) == ["ordinary"]
    assert client.get("/files", params={"path": str(root / ".kube")}).status_code == 400


def test_an_ordinary_linked_directory_is_still_served(client, root):
    _link_directory(root, "current")
    for route in ("/files/read", "/files/raw"):
        assert client.get(route, params={"path": str(root / "current" / "config")}).status_code == 200
    assert _listed(client, root / "current") == ["config"]
    assert _listed(client, root) == ["current", "ordinary"]


def test_a_root_with_a_secret_looking_name_still_serves_its_files(client, tmp_path, monkeypatch):
    allowed = tmp_path / "secrets"
    allowed.mkdir()
    monkeypatch.setattr(files_admin_paths, "_admin_roots", lambda: [str(allowed)])
    target = _write(allowed, "notes.txt")
    assert client.get("/files/read", params={"path": str(target)}).status_code == 200
    assert _listed(client, allowed) == ["notes.txt"]


@pytest.mark.parametrize("route", ["/files", "/files/read", "/files/raw"])
def test_the_system_config_directory_is_refused_even_when_a_root_reaches_it(client, root, monkeypatch, route):
    """A logs directory configured inside it must not open it (#23641)."""
    config_dir = root / "system-config"
    config_dir.mkdir()
    target = _write(config_dir, "settings.txt")
    monkeypatch.setattr(files_admin_paths.config.path, "system_config_dir", str(config_dir))
    monkeypatch.setattr(files_admin_paths, "_admin_roots", lambda: [str(root), str(config_dir)])
    path = config_dir if route == "/files" else target

    assert client.get(route, params={"path": str(path)}).status_code == 400
    assert "system-config" not in _listed(client, root)


def test_the_system_config_directory_comes_from_the_ssot_config(monkeypatch):
    monkeypatch.delenv("AUTOBOT_SYSTEM_CONFIG_DIR", raising=False)
    assert PathConfig().system_config_dir == "/etc/autobot"
    monkeypatch.setenv("AUTOBOT_SYSTEM_CONFIG_DIR", "/srv/autobot-config")
    assert PathConfig().system_config_dir == "/srv/autobot-config"


def test_an_ordinary_path_costs_no_resolve_per_ancestor(root, monkeypatch):
    """A deep path must not cost the event loop one resolve for each of its parts (#23641)."""
    calls = []
    real = files_admin_paths.os.path.realpath
    monkeypatch.setattr(files_admin_paths.os.path, "realpath", lambda p: calls.append(p) or real(p))

    def resolves(depth):
        calls.clear()
        path = root.joinpath(*["a"] * depth)
        assert not files_admin_paths._is_secret_path(path, path)
        return len(calls)

    assert resolves(50) == resolves(1)
