# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The terminal tool's backend reads use the SSOT backend URL (#22153)."""

from autobot_shared.ssot_config import config
from tools import terminal_backend_client


def test_the_backend_url_is_plain_http_on_the_backend_port_by_default(monkeypatch) -> None:
    monkeypatch.setattr(config.tls, "backend_tls_enabled", False)
    assert terminal_backend_client._backend_url() == f"http://{config.vm.main}:{config.port.backend}"


def test_the_backend_url_follows_backend_tls(monkeypatch) -> None:
    monkeypatch.setattr(config.tls, "backend_tls_enabled", True)
    assert terminal_backend_client._backend_url() == f"https://{config.vm.main}:{config.tls.backend_tls_port}"
