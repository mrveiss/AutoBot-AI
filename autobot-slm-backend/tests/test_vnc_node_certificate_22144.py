# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The VNC proxy accepts a node's certificate when the fleet's own CA signed it, and no other (#22144).

An update gives each node a certificate from the fleet CA and puts that CA's certificate next to it, into no
system trust store. The proxy asked the system's store alone, so it refused every node: the signed-in socket
opened and closed again with "VNC server unavailable". These tests shake hands with a real TLS listener.
"""

from __future__ import annotations

import asyncio
import shutil
import ssl
import subprocess
from pathlib import Path

import pytest

from services import vnc_proxy_target

_LOOPBACK = "127.0.0.1"


def _openssl(*args) -> None:
    subprocess.run(["openssl", *map(str, args)], check=True, capture_output=True)


def _authority(folder: Path) -> Path:
    folder.mkdir()
    _openssl(
        *("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=Test Fleet CA"),
        *("-addext", "keyUsage=critical,keyCertSign,cRLSign"),
        *("-keyout", folder / "ca-key.pem", "-out", folder / "ca-cert.pem"),
    )
    return folder


def _node_listener(ca: Path, folder: Path) -> ssl.SSLContext:
    """The server side of a node whose certificate *ca* signed for its address."""
    extensions = folder / "extensions"
    extensions.write_text(
        f"subjectAltName=IP:{_LOOPBACK}\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n", encoding="utf-8"
    )
    request, cert, key = (folder / name for name in ("request.pem", "node-cert.pem", "node-key.pem"))
    _openssl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=node", "-keyout", key, "-out", request)
    signer = ("-CA", ca / "ca-cert.pem", "-CAkey", ca / "ca-key.pem", "-set_serial", 1)
    _openssl("x509", "-req", "-in", request, *signer, "-extfile", extensions, "-out", cert)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(cert, key)
    return context


async def _shake_hands(listener: ssl.SSLContext) -> None:
    server = await asyncio.start_server(lambda _reader, writer: writer.close(), _LOOPBACK, 0, ssl=listener)
    try:
        port = server.sockets[0].getsockname()[1]
        _, writer = await asyncio.open_connection(_LOOPBACK, port, ssl=vnc_proxy_target.upstream_ssl_context())
        writer.close()
    finally:
        server.close()


@pytest.fixture
def cert_dir(tmp_path, monkeypatch) -> Path:
    """This machine's certificate directory, and nothing else that names an authority."""
    for name in ("AUTOBOT_TLS_CA_PATH", "AUTOBOT_SKIP_TLS_VERIFY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(vnc_proxy_target.settings, "verify_ssl", True, raising=False)
    directory = tmp_path / "certs"
    directory.mkdir()
    monkeypatch.setenv("AUTOBOT_TLS_REMOTE_CERT_DIR", str(directory))
    monkeypatch.setenv("AUTOBOT_TLS_CERT_DIR", str(tmp_path / "no-project-ca"))
    return directory


async def test_a_node_with_a_certificate_from_the_fleet_ca_is_accepted(tmp_path, cert_dir):
    ca = _authority(tmp_path / "fleet")
    await asyncio.to_thread(shutil.copyfile, ca / "ca-cert.pem", cert_dir / "ca-cert.pem")
    await _shake_hands(_node_listener(ca, tmp_path))


@pytest.mark.parametrize("placed", [True, False], ids=["another authority", "no fleet CA on this machine"])
async def test_any_other_certificate_is_still_refused(tmp_path, cert_dir, placed):
    if placed:
        fleet = _authority(tmp_path / "fleet")
        await asyncio.to_thread(shutil.copyfile, fleet / "ca-cert.pem", cert_dir / "ca-cert.pem")
    with pytest.raises(ssl.SSLCertVerificationError):
        await _shake_hands(_node_listener(_authority(tmp_path / "other"), tmp_path))


def test_without_a_fleet_ca_verification_stays_on(cert_dir):
    context = vnc_proxy_target.upstream_ssl_context()
    assert (context.verify_mode, context.check_hostname) == (ssl.CERT_REQUIRED, True)


def test_the_shared_skip_switch_does_not_turn_verification_off(cert_dir, monkeypatch):
    monkeypatch.setenv("AUTOBOT_SKIP_TLS_VERIFY", "true")
    context = vnc_proxy_target.upstream_ssl_context()
    assert (context.verify_mode, context.check_hostname) == (ssl.CERT_REQUIRED, True)
