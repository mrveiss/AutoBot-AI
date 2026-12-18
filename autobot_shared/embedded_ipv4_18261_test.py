# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One embedded-IPv4 unwrap (mapped, NAT64, compat, Teredo) shared by the guard and the allowlist (#18261)."""

from __future__ import annotations

import ipaddress
from unittest.mock import patch

import pytest

from autobot_shared import egress_allowlist as al
from autobot_shared.url_safety import embedded_ipv4, is_public_url, resolve_safe_ip_async

_GETADDRINFO = "autobot_shared.url_safety.socket.getaddrinfo"


def _teredo(client: str) -> str:
    """The Teredo address (2001::/32) whose obfuscated client field carries *client*."""
    obfuscated = int(ipaddress.IPv4Address(client)) ^ 0xFFFFFFFF
    return str(ipaddress.IPv6Address((0x20010000 << 96) | (0x01020304 << 64) | (0x8000 << 48) | obfuscated))


# (encoding, metadata form, loopback form)
_ENCODINGS = {
    "mapped": ("::ffff:169.254.169.254", "::ffff:127.0.0.1"),
    "nat64": ("64:ff9b::a9fe:a9fe", "64:ff9b::7f00:1"),
    "compat": ("::a9fe:a9fe", "::7f00:1"),
    "teredo": (_teredo("169.254.169.254"), _teredo("127.0.0.1")),
}


@pytest.mark.parametrize(("encoding", "metadata", "loopback"), [(k, *v) for k, v in _ENCODINGS.items()])
def test_each_encoding_unwraps_to_its_ipv4(encoding: str, metadata: str, loopback: str) -> None:
    assert embedded_ipv4(ipaddress.ip_address(metadata)) == ipaddress.IPv4Address("169.254.169.254")
    assert embedded_ipv4(ipaddress.ip_address(loopback)) == ipaddress.IPv4Address("127.0.0.1")


@pytest.mark.parametrize("plain", ["::", "::1", "2002:a9fe:a9fe::", "2606:2800:220:1::1", "8.8.8.8"])
def test_non_embedding_addresses_are_not_unwrapped(plain: str) -> None:
    assert embedded_ipv4(ipaddress.ip_address(plain)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("encoding", "metadata", "loopback"), [(k, *v) for k, v in _ENCODINGS.items()])
async def test_the_guard_refuses_each_encoding_of_metadata_and_loopback(encoding, metadata, loopback) -> None:
    for literal in (metadata, loopback):
        assert is_public_url(f"http://[{literal}]/") is False
        with patch(_GETADDRINFO, side_effect=AssertionError("a literal must never reach the resolver")):
            with pytest.raises(ValueError, match="non-public"):
                await resolve_safe_ip_async(literal)


@pytest.mark.asyncio
async def test_6to4_stays_refused_whole() -> None:
    assert is_public_url("http://[2002:a9fe:a9fe::]/") is False
    with pytest.raises(ValueError, match="non-public"):
        await resolve_safe_ip_async("2002:a9fe:a9fe::")


@pytest.mark.asyncio
async def test_a_public_ipv4_inside_nat64_is_not_refused() -> None:
    assert is_public_url("http://[64:ff9b::808:808]/") is True
    assert await resolve_safe_ip_async("64:ff9b::808:808") == "64:ff9b::808:808"


@pytest.mark.asyncio
async def test_a_private_ipv4_inside_nat64_is_refused_unless_private_is_allowed() -> None:
    with pytest.raises(ValueError, match="non-public"):
        await resolve_safe_ip_async("64:ff9b::a00:5")  # 10.0.0.5
    assert await resolve_safe_ip_async("64:ff9b::a00:5", allow_private=True) == "64:ff9b::a00:5"


@pytest.mark.parametrize(
    "host",
    [m for m, _ in _ENCODINGS.values()]
    + ["2002:a9fe:a9fe::", "fd00:ec2::254%x", "fd00:ec2::254%eth0", "::ffff:0.0.0.0"],
)
def test_the_allowlist_refuses_metadata_in_every_encoding_and_with_a_zone_id(host: str) -> None:
    assert al._never_internal(f"http://[{host}]:80") is True


@pytest.mark.parametrize(
    "host", ["127.0.0.1", "10.0.0.5", "::1", "64:ff9b::7f00:1", "64:ff9b::a00:5", "64:ff9b::808:808"]
)
def test_the_allowlist_still_trusts_loopback_and_private_internal_nodes(host: str) -> None:
    origin = f"http://[{host}]:80" if ":" in host else f"http://{host}:80"
    assert al._never_internal(origin) is False
