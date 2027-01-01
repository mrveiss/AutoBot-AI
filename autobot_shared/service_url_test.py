# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The one service-URL builder (#22153)."""

from __future__ import annotations

import pytest

from autobot_shared.service_registry_core import build_base_url
from autobot_shared.service_url import service_url, url_host


def test_the_scheme_comes_from_the_tls_flag_not_from_the_port() -> None:
    assert service_url("node-a", 443) == "http://node-a:443"
    assert service_url("node-a", 8000, tls=True) == "https://node-a:8000"


@pytest.mark.parametrize(
    ("path", "expected"),
    [("", "http://node-a:80"), ("/health", "http://node-a:80/health"), ("health", "http://node-a:80/health")],
)
def test_a_path_is_appended_with_one_leading_slash_and_none_is_invented(path: str, expected: str) -> None:
    assert service_url("node-a", "80", path=path) == expected


@pytest.mark.parametrize(
    ("host", "expected"),
    [("::1", "[::1]"), ("[::1]", "[::1]"), ("192.0.2.7", "192.0.2.7"), ("node-a", "node-a")],
)
def test_only_an_ipv6_literal_is_bracketed(host: str, expected: str) -> None:
    assert url_host(host) == expected


def test_the_registry_builder_brackets_an_ipv6_literal_too() -> None:
    assert build_base_url("https", "::1", 8443) == "https://[::1]:8443"
