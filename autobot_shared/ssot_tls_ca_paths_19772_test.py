# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The CA certificate and key follow ``AUTOBOT_TLS_CERT_DIR`` unless set themselves (#19772)."""

from __future__ import annotations

import pytest

from autobot_shared.env_drift_detector import _default_as_str
from autobot_shared.ssot_tls import TLSConfig

_NAMES = ("AUTOBOT_TLS_CERT_DIR", "AUTOBOT_TLS_CA_CERT", "AUTOBOT_TLS_CA_KEY")


@pytest.fixture
def paths(monkeypatch):
    """``(ca_cert, ca_key)`` under the given environment, without the checkout's own ``.env``."""

    def read(**env: str) -> tuple[str, str]:
        for name in _NAMES:
            monkeypatch.delenv(name, raising=False)
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        config = TLSConfig(_env_file=None)
        return config.ca_cert, config.ca_key

    return read


def test_moving_the_directory_moves_both(paths) -> None:
    assert paths() == ("certs/ca/ca-cert.pem", "certs/ca/ca-key.pem")
    assert paths(AUTOBOT_TLS_CERT_DIR="/srv/pki") == ("/srv/pki/ca/ca-cert.pem", "/srv/pki/ca/ca-key.pem")


def test_a_path_set_on_its_own_stays(paths) -> None:
    moved = {"AUTOBOT_TLS_CERT_DIR": "/srv/pki"}
    assert paths(**moved, AUTOBOT_TLS_CA_CERT="/own/ca.pem") == ("/own/ca.pem", "/srv/pki/ca/ca-key.pem")
    assert paths(**moved, AUTOBOT_TLS_CA_KEY="/own/key.pem") == ("/srv/pki/ca/ca-cert.pem", "/own/key.pem")


def test_a_blank_directory_is_the_default_one_not_the_file_system_root(paths) -> None:
    assert paths(AUTOBOT_TLS_CERT_DIR="") == ("certs/ca/ca-cert.pem", "certs/ca/ca-key.pem")


def test_the_drift_report_names_the_default_that_applies() -> None:
    fields = TLSConfig.model_fields
    assert _default_as_str(fields["ca_cert"], fields) == "certs/ca/ca-cert.pem"
    assert _default_as_str(fields["cert_dir"], fields) == "certs"
