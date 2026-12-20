# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One embedded-IPv4 unwrap (mapped, NAT64, compat, Teredo) shared by the guard and the allowlist (#18261)."""

from __future__ import annotations

import ipaddress
import socket
from unittest.mock import patch

import pytest

from autobot_shared import egress_allowlist as al
from autobot_shared.url_safety import (
    LOOPBACK,
    PRIVATE,
    PUBLIC,
    _ip_is_public,
    embedded_ipv4,
    ip_locality,
    is_public_url,
    resolve_safe_ip_async,
    resolve_url_addresses_async,
)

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
@pytest.mark.parametrize("allow_private", [False, True])
@pytest.mark.parametrize(("encoding", "metadata", "loopback"), [(k, *v) for k, v in _ENCODINGS.items()])
async def test_the_guard_refuses_each_encoding_of_metadata_and_loopback(
    encoding, metadata, loopback, allow_private
) -> None:
    """With allow_private the outer address of compat/Teredo is no longer blocked, so only the unwrap refuses."""
    for literal in (metadata, loopback):
        assert is_public_url(f"http://[{literal}]/", allow_private=allow_private) is False
        with patch(_GETADDRINFO, side_effect=AssertionError("a literal must never reach the resolver")):
            with pytest.raises(ValueError, match="non-public"):
                await resolve_safe_ip_async(literal, allow_private=allow_private)


@pytest.mark.parametrize("address", ["64:ff9b:1::a00:5", "64:ff9b:1::808:808"])
def test_the_rfc8215_local_use_nat64_prefix_is_refused_even_when_private_is_allowed(address: str) -> None:
    ip = ipaddress.ip_address(address)
    assert _ip_is_public(ip, allow_private=True) is False
    assert is_public_url(f"http://[{address}]/", allow_private=True) is False


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("::ffff:10.0.0.5", PRIVATE),
        ("::ffff:127.0.0.1", LOOPBACK),
        ("64:ff9b::a00:5", PUBLIC),
        ("::a00:5", PUBLIC),
        (_teredo("8.8.8.8"), PRIVATE),  # 2001::/32 is private by its own address; a full unwrap would say PUBLIC
    ],
)
def test_locality_unwraps_a_mapped_address_only(address: str, expected: str) -> None:
    """NAT64/compat/Teredo around a private IPv4 are not private destinations: they keep their own class."""
    assert ip_locality(ipaddress.ip_address(address)) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["http://8.8.8.8%25x/", "http://8.8.8.8%/"])
async def test_a_bad_zone_in_a_url_is_not_taken_as_a_literal_address(url: str) -> None:
    with patch(_GETADDRINFO, side_effect=socket.gaierror("no such host")):
        assert await resolve_url_addresses_async(url) == []


@pytest.mark.asyncio
async def test_valid_literals_in_a_url_are_returned_without_brackets_or_zone() -> None:
    with patch(_GETADDRINFO, side_effect=AssertionError("no lookup for a literal")):
        assert await resolve_url_addresses_async("http://[2606:2800:220:1::1]/") == [
            ipaddress.ip_address("2606:2800:220:1::1")
        ]
        assert await resolve_url_addresses_async("http://8.8.8.8/") == [ipaddress.ip_address("8.8.8.8")]


@pytest.mark.asyncio
async def test_6to4_stays_refused_whole() -> None:
    assert is_public_url("http://[2002:a9fe:a9fe::]/") is False
    with pytest.raises(ValueError, match="non-public"):
        await resolve_safe_ip_async("2002:a9fe:a9fe::")


@pytest.mark.asyncio
@pytest.mark.parametrize("address", ["64:ff9b::808:808", "64:ff9b::a00:5"])
@pytest.mark.parametrize("allow_private", [False, True])
async def test_nat64_stays_refused_whole_by_the_guard_whatever_it_embeds(address: str, allow_private: bool) -> None:
    """Unchanged from main: ::/8 is reserved, so even a public IPv4 inside NAT64 is refused (no policy widening).

    These cases hold with or without the embedded unwrap; the unwrap itself is pinned by the direct
    ``embedded_ipv4`` tests and by the allowlist tests below.
    """
    assert is_public_url(f"http://[{address}]/", allow_private=allow_private) is False
    with pytest.raises(ValueError, match="non-public"):
        await resolve_safe_ip_async(address, allow_private=allow_private)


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


# The unspecified address 0.0.0.0 written in each encoding (#18261 AC1). Only the unwrap can catch these: the raw
# IPv6 address is neither unspecified nor link-local, so each case fails if its unwrap is removed.
_UNSPECIFIED_BY_UNWRAP = {
    "nat64": "64:ff9b::",
    "6to4": "2002::",
    "teredo": _teredo("0.0.0.0"),
}


@pytest.mark.parametrize(("encoding", "host"), list(_UNSPECIFIED_BY_UNWRAP.items()))
def test_the_allowlist_refuses_the_unspecified_address_in_every_encoding(encoding: str, host: str) -> None:
    raw = ipaddress.ip_address(host)
    assert not (raw.is_unspecified or raw.is_link_local), f"{encoding}: the raw form must not be refused on its own"
    assert al._never_internal(f"http://[{host}]:80") is True


@pytest.mark.parametrize(("encoding", "host"), [("compat", "::"), ("mapped", "::ffff:0.0.0.0")])
def test_contrast_compat_and_mapped_unspecified_are_refused_as_the_address_itself(encoding: str, host: str) -> None:
    """``::0.0.0.0`` is ``::`` itself, and the stdlib reports ``::ffff:0.0.0.0`` unspecified: no unwrap is involved."""
    assert ipaddress.ip_address(host).is_unspecified
    assert al._never_internal(f"http://[{host}]:80") is True
