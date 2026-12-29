# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM admin file browser never lists, reads or downloads secret material (#23641, #23684, #23693)."""

import base64
import json
import os

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.hazmat.primitives.serialization import pkcs12
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import files, files_admin_paths, files_admin_raw
from autobot_shared import key_material
from autobot_shared.ssot_config import PathConfig

_SECRETS = (
    ".env",
    ".env.local",
    ".env-production",
    ".envrc",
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


_ROUTES = ("/files/read", "/files/raw")
_PEM, _DER = serialization.Encoding.PEM, serialization.Encoding.DER
_PLAIN = serialization.NoEncryption()
_LOCKED = serialization.BestAvailableEncryption(b"x" * 12)
_PKCS8 = serialization.PrivateFormat.PKCS8


def _armoured(kind, body=b"\x00" * 48):
    """A PGP block of *kind*: put together here, so that this file holds no key header itself."""
    return f"-----BEGIN PGP {kind} KEY BLOCK-----\n\n{base64.b64encode(body).decode()}\n".encode()


def _jwk(kind: str, member: str) -> str:
    return json.dumps({"kty": kind, "kid": "1", member: "x" * 43})


def _key_files():
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(_PEM, _PKCS8, _PLAIN)
    openssh = serialization.PrivateFormat.OpenSSH
    return {
        "pem": pem,
        "pem-sec1": key.private_bytes(_PEM, serialization.PrivateFormat.TraditionalOpenSSL, _PLAIN),
        "pem-encrypted": key.private_bytes(_PEM, _PKCS8, _LOCKED),
        "pem-after-other-text": b"# the certificate chain comes first\n" * 100 + pem,
        "pem-in-json": b'{"key": "' + pem.replace(b"\n", b"\\n") + b'"}',
        "pem-in-json-with-escaped-slashes": f"-----BEGIN {'PRIVATE'} KEY-----\\nMIG\\/A{'b' * 60}".encode(),
        "pem-cut-off-by-the-bound": b"#" * (key_material.HEAD_BYTES - 33) + b"\n" + pem,
        "openssh": ed25519.Ed25519PrivateKey.generate().private_bytes(_PEM, openssh, _PLAIN),
        "der-pkcs8": key.private_bytes(_DER, _PKCS8, _PLAIN),
        "der-sec1": key.private_bytes(_DER, serialization.PrivateFormat.TraditionalOpenSSL, _PLAIN),
        "der-encrypted": key.private_bytes(_DER, _PKCS8, _LOCKED),
        "pkcs12": pkcs12.serialize_key_and_certificates(b"name", key, None, None, _LOCKED),
        "pgp-armour": _armoured("PRIVATE"),
        "pgp-binary": b"\x95\x01\xd8\x04\x5f\x00\x00\x00\x01" + b"\x00" * 40,
        "java-keystore": b"\xfe\xed\xfe\xed\x00\x00\x00\x02\x00\x00\x00\x01",
        "java-jceks-keystore": b"\xce\xce\xce\xce\x00\x00\x00\x02\x00\x00\x00\x01",
        "keepass": b"\x03\xd9\xa2\x9a\x67\xfb\x4b\xb5\x01\x00\x04\x00",
        "putty": b"PuTTY-User-Key-File-3: ssh-ed25519\r\nEncryption: none\r\n",
        "jwk": _jwk("EC", "d").encode(),
        "jwk-kind-last": f'{{"d": "{"x" * 43}", "kty": "OKP"}}'.encode(),
        "jwk-shared": _jwk("oct", "k").encode(),
        "jwk-inside-a-json-string": json.dumps({"key": _jwk("RSA", "d")}).encode(),
        "commercial-ssh": f"---- BEGIN SSH2 ENCRYPTED {'PRIVATE'} KEY ----\nComment: key\n".encode(),
    }


def _public_files():
    public = ec.generate_private_key(ec.SECP256R1()).public_key()
    spki = serialization.PublicFormat.SubjectPublicKeyInfo
    certificate = "-----BEGIN CERTIFICATE-----\n" + "MIIB" * 16 + "\n-----END CERTIFICATE-----\n"
    return {
        "certificate": certificate.encode(),
        "public-pem": public.public_bytes(_PEM, spki),
        "public-der": public.public_bytes(_DER, spki),
        "public-openssh": public.public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH),
        "public-pgp": _armoured("PUBLIC"),
        "public-jwk": _jwk("EC", "x").encode(),
        "public-jwk-beside-another-object": f'[{_jwk("EC", "x")}, {{"d": "{"x" * 60}"}}]'.encode(),
        "document-that-names-the-header": f"A key starts with -----BEGIN {'PRIVATE'} KEY-----, then its text.".encode(),
        "empty": b"",
    }


_KEY_FILES, _PUBLIC_FILES = _key_files(), _public_files()


@pytest.mark.parametrize("kind", _KEY_FILES)
def test_a_key_under_a_neutral_name_is_refused_by_its_content(client, root, kind):
    target = root / "backup.dat"
    target.write_bytes(_KEY_FILES[kind])
    for route in _ROUTES:
        assert client.get(route, params={"path": str(target)}).status_code == 400
    assert _listed(client, root) == []


@pytest.mark.parametrize("kind", _PUBLIC_FILES)
def test_public_material_and_ordinary_content_are_still_served(client, root, kind):
    target = root / "backup.dat"
    target.write_bytes(_PUBLIC_FILES[kind])
    for route in _ROUTES:
        assert client.get(route, params={"path": str(target)}).status_code == 200
    assert _listed(client, root) == ["backup.dat"]


def test_a_link_to_a_key_under_a_neutral_name_is_refused(client, root):
    (root / "backup.dat").write_bytes(_KEY_FILES["pem"])
    (root / "notes.txt").symlink_to(root / "backup.dat")
    for route in _ROUTES:
        assert client.get(route, params={"path": str(root / "notes.txt")}).status_code == 400
    assert _listed(client, root) == []


def test_a_pipe_is_never_opened_for_the_check(client, root, monkeypatch):
    """Opening a pipe waits for its other end; a listing must not (#23684)."""
    os.mkfifo(root / "pipe")
    opened = []
    real = os.open
    monkeypatch.setattr(key_material.os, "open", lambda p, *a, **k: opened.append(p) or real(p, *a, **k))
    assert _listed(client, root) == ["pipe"]
    assert root / "pipe" not in opened


def test_a_file_that_cannot_be_read_for_the_check_is_refused(client, root, monkeypatch):
    target = _write(root, "notes.txt")
    real = os.open

    def deny(path, *args, **kwargs):
        if path == target:
            raise PermissionError(path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(key_material.os, "open", deny)
    for route in _ROUTES:
        assert client.get(route, params={"path": str(target)}).status_code == 400
    assert _listed(client, root) == []


def test_the_check_reads_no_more_than_its_bound(root, monkeypatch):
    seen = []
    monkeypatch.setattr(key_material, "is_key_material", lambda head: seen.append(len(head)) or False)
    (root / "big.bin").write_bytes(b"a" * (key_material.HEAD_BYTES * 3))
    assert not key_material.holds_key_material(root / "big.bin")
    assert seen == [key_material.HEAD_BYTES]


@pytest.mark.parametrize("target", [".kube", "../root/.kube", "{root}/.kube"])
def test_a_secret_name_on_a_link_in_between_is_refused(client, root, target):
    """``alias -> .kube -> ordinary``: the name is neither asked for nor in the resolved path (#23693)."""
    _link_directory(root, ".kube")
    (root / "alias").symlink_to(target.format(root=root), target_is_directory=True)
    for asked in (f"{root}/alias/config", f"/{root}/alias/config"):
        for route in _ROUTES:
            assert client.get(route, params={"path": asked}).status_code == 400
    assert client.get("/files", params={"path": str(root / "alias")}).status_code == 400
    assert _listed(client, root) == ["ordinary"]


def test_a_chain_of_ordinary_links_is_still_served(client, root):
    _link_directory(root, "first")
    (root / "second").symlink_to("first", target_is_directory=True)
    for route in _ROUTES:
        assert client.get(route, params={"path": str(root / "second" / "config")}).status_code == 200
    assert _listed(client, root) == ["first", "ordinary", "second"]


@pytest.mark.parametrize("links", [{"a": "a"}, {"a": "b", "b": "a"}])
def test_a_link_loop_is_refused(client, root, links):
    for name, target in links.items():
        (root / name).symlink_to(target)
    for asked in (root / "a", root / "a" / "config"):
        for route in ("/files", *_ROUTES):
            assert client.get(route, params={"path": str(asked)}).status_code == 400
    assert _listed(client, root) == []


def test_a_chain_longer_than_the_system_follows_is_refused(client, root):
    _write(root, "link0")
    for number in range(files_admin_paths._MAX_LINKS + 1):
        (root / f"link{number + 1}").symlink_to(f"link{number}")
    longest = files_admin_paths._MAX_LINKS
    assert client.get("/files/read", params={"path": str(root / f"link{longest}")}).status_code == 200
    assert client.get("/files/read", params={"path": str(root / f"link{longest + 1}")}).status_code == 400


def test_a_path_without_links_reads_no_link(client, root, monkeypatch):
    _write(root, "a/b/notes.txt")
    read = []
    real = os.readlink
    monkeypatch.setattr(files_admin_paths.os, "readlink", lambda p, **k: read.append(p) or real(p, **k))
    assert client.get("/files/read", params={"path": str(root / "a/b/notes.txt")}).status_code == 200
    assert read == []
