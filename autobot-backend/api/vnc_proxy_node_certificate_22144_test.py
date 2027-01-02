# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every connection of the VNC proxy to the desktop node checks its certificate against the fleet's CA (#22144).

Nodes have their certificate from the fleet's own CA, which no system trust store holds. With aiohttp's default
check the page, its files, the status probe and the desktop's socket were all refused.
"""

from __future__ import annotations

import os
import shutil
import ssl
import subprocess
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api import vnc_proxy

_ENDPOINT = "https://desk.example.test:6080"
_USER = {"username": "alice"}


def _make_ca(folder, name: str = "Test Fleet CA"):
    """A new CA's certificate, in a folder of its own."""
    folder.mkdir()
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN={name}"]
        + ["-keyout", str(folder / "ca-key.pem"), "-out", str(folder / "ca-cert.pem")],
        check=True,
        capture_output=True,
    )
    return folder / "ca-cert.pem"


def _forget_contexts() -> None:
    vnc_proxy._trust_in.cache_clear()
    vnc_proxy._trust_without_a_file.cache_clear()


@pytest.fixture
def cert_dir(tmp_path, monkeypatch):
    """This node's certificate directory, still without a CA, and nothing else that names one."""
    directory = tmp_path / "certs"
    directory.mkdir()
    for name in ("AUTOBOT_TLS_CA_PATH", "AUTOBOT_SKIP_TLS_VERIFY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AUTOBOT_TLS_CERT_DIR", str(tmp_path / "no-project-ca"))
    monkeypatch.setenv("AUTOBOT_TLS_REMOTE_CERT_DIR", str(directory))
    monkeypatch.setattr(vnc_proxy.config.misc, "tls_ca_path", "")
    monkeypatch.setattr(vnc_proxy, "_upstream_endpoint", AsyncMock(return_value=_ENDPOINT))
    _forget_contexts()
    yield directory
    _forget_contexts()


@pytest.fixture
def fleet_ca(tmp_path, cert_dir):
    """The CA where an update puts it. The backend's environment does not name it: it was rendered before."""
    return shutil.copyfile(_make_ca(tmp_path / "fleet"), cert_dir / "ca-cert.pem")


def _trusts(context, name: str) -> bool:
    return any((("commonName", name),) in ca["subject"] for ca in context.get_ca_certs())


def _trusts_the_fleet_ca(context) -> bool:
    return _trusts(context, "Test Fleet CA")


class _Answer:
    status = 200
    headers = {"Content-Type": "text/javascript"}

    async def read(self):
        return b""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


@pytest.mark.parametrize(
    "ask",
    [
        lambda: vnc_proxy.get_vnc_client("desktop", current_user=_USER),
        lambda: vnc_proxy.proxy_vnc_assets("desktop", "core/rfb.js", current_user=_USER),
        lambda: vnc_proxy.probe_vnc_status("desktop"),
    ],
    ids=["page", "file", "status"],
)
async def test_a_fetch_from_the_node_trusts_the_fleet_ca(fleet_ca, ask):
    client = MagicMock(get=AsyncMock(return_value=_Answer()))
    with patch("api.vnc_proxy.get_http_client", return_value=client):
        await ask()
    context = client.get.await_args.kwargs["ssl"]
    assert _trusts_the_fleet_ca(context) and context.check_hostname


async def test_the_desktops_socket_trusts_the_fleet_ca(fleet_ca):
    connection = MagicMock(__aenter__=AsyncMock(), __aexit__=AsyncMock(return_value=False))
    session = MagicMock(ws_connect=MagicMock(return_value=connection))
    tracked = MagicMock(__aenter__=AsyncMock(return_value=session), __aexit__=AsyncMock(return_value=False))
    client = MagicMock(tracked_session=MagicMock(return_value=tracked))
    with (
        patch("api.vnc_proxy.enforce_ws_origin", AsyncMock(return_value=True)),
        patch("api.vnc_proxy.enforce_ws_desktop_auth", AsyncMock(return_value=_USER)),
        patch("api.vnc_proxy.accept_websocket", AsyncMock()),
        patch("api.vnc_proxy.resolve_desktop_vm", AsyncMock()),
        patch("api.vnc_proxy.record_observation", AsyncMock()),
        patch("api.vnc_proxy.assert_egress_policy", AsyncMock()),
        patch("api.vnc_proxy._authenticate_then_relay", AsyncMock()),
        patch("api.vnc_proxy.get_http_client", return_value=client),
    ):
        await vnc_proxy.websocket_proxy(MagicMock(close=AsyncMock()), "desktop")
    assert _trusts_the_fleet_ca(session.ws_connect.call_args.kwargs["ssl"])


async def test_the_files_of_one_node_share_one_context(fleet_ca):
    """aiohttp keeps a connection per context: one per file would open a new connection for every file."""
    assert await vnc_proxy._node_tls() is await vnc_proxy._node_tls()


@pytest.mark.parametrize("endpoint", [_ENDPOINT, "https://127.0.0.1:6080", "https://localhost:6080"])
async def test_without_a_ca_the_certificate_is_still_checked(cert_dir, monkeypatch, endpoint):
    """The shared context accepts any certificate of a loopback address it is told of when it finds no CA."""
    monkeypatch.setattr(vnc_proxy, "_upstream_endpoint", AsyncMock(return_value=endpoint))
    client = MagicMock(get=AsyncMock(return_value=_Answer()))
    with patch("api.vnc_proxy.get_http_client", return_value=client):
        await vnc_proxy.probe_vnc_status("desktop")
    context = client.get.await_args.kwargs["ssl"]
    assert (context.verify_mode, context.check_hostname) == (ssl.CERT_REQUIRED, True)


async def test_without_a_ca_one_context_is_built_for_all_connections(cert_dir):
    assert await vnc_proxy._node_tls() is await vnc_proxy._node_tls()


async def test_a_ca_placed_while_the_backend_runs_is_trusted_without_a_restart(tmp_path, cert_dir):
    assert not _trusts_the_fleet_ca(await vnc_proxy._node_tls())
    shutil.copyfile(_make_ca(tmp_path / "fleet"), cert_dir / "ca-cert.pem")
    assert _trusts_the_fleet_ca(await vnc_proxy._node_tls())


async def test_a_replaced_ca_is_trusted_instead_of_the_old_one(tmp_path, cert_dir, fleet_ca):
    assert _trusts_the_fleet_ca(await vnc_proxy._node_tls())
    shutil.copyfile(_make_ca(tmp_path / "next", "Next Fleet CA"), fleet_ca)
    os.utime(fleet_ca, ns=(0, os.stat(fleet_ca).st_mtime_ns + 1_000_000_000))
    context = await vnc_proxy._node_tls()
    assert _trusts(context, "Next Fleet CA") and not _trusts_the_fleet_ca(context)


async def test_the_file_the_environment_names_comes_first(tmp_path, fleet_ca, monkeypatch):
    named = _make_ca(tmp_path / "named", "Named CA")
    monkeypatch.setattr(vnc_proxy.config.misc, "tls_ca_path", str(named))
    assert _trusts(await vnc_proxy._node_tls(), "Named CA")
    monkeypatch.setattr(vnc_proxy.config.misc, "tls_ca_path", str(tmp_path / "gone.pem"))
    assert _trusts_the_fleet_ca(await vnc_proxy._node_tls())
