# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``resolve_safe_ip_async`` classifies an IP literal itself, never by the resolver's answer (#23332)."""

from __future__ import annotations

import socket
from unittest.mock import patch

import pytest

from autobot_shared.url_safety import is_public_url, resolve_safe_ip_async

_GETADDRINFO = "autobot_shared.url_safety.socket.getaddrinfo"
_REFUSED = [
    "127.0.0.1",
    "10.0.0.5",
    "192.168.1.1",
    "172.16.0.1",
    "169.254.169.254",
    "0.0.0.0",
    "::1",
    "fe80::1",
    "fc00::1",
    "::ffff:169.254.169.254",
]
_MALFORMED = [
    "8.8.8.8]",
    "[8.8.8.8",
    "[[8.8.8.8]]",
    "[::1",
    "8.8.8.8%x",
    "fe80::1%",
    "2606:2800:220:1::1%",
]  # stray brackets: never a literal
_PUBLIC = ["93.184.216.34", "8.8.8.8", "2606:2800:220:1:248:1893:25c8:1946"]


class _Spy:
    """A getaddrinfo that answers a PUBLIC address for everything (the broken-shim case) and counts calls.

    Local, because autobot_shared tests cannot import testkit.
    """

    def __init__(self) -> None:
        self.calls: list = []

    def __call__(self, host, *args, **kwargs):
        self.calls.append(host)
        return [(2, 1, 6, "", ("93.184.216.34", 0))]


@pytest.mark.asyncio
@pytest.mark.parametrize("literal", _REFUSED)
async def test_a_non_public_literal_is_refused_without_a_resolver_call(literal: str) -> None:
    spy = _Spy()
    with patch(_GETADDRINFO, spy):
        with pytest.raises(ValueError, match="resolves to a non-public address"):
            await resolve_safe_ip_async(literal)
    assert spy.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("literal", _PUBLIC)
async def test_a_public_literal_is_returned_without_a_resolver_call(literal: str) -> None:
    spy = _Spy()
    with patch(_GETADDRINFO, spy):
        assert await resolve_safe_ip_async(literal) == literal
    assert spy.calls == []


@pytest.mark.asyncio
async def test_a_bracketed_ipv6_literal_is_classified_too() -> None:
    spy = _Spy()
    with patch(_GETADDRINFO, spy):
        with pytest.raises(ValueError, match="non-public"):
            await resolve_safe_ip_async("[::1]")
    assert spy.calls == []


@pytest.mark.asyncio
async def test_a_hostname_still_goes_through_the_resolver_and_follows_its_answer() -> None:
    spy = _Spy()
    with patch(_GETADDRINFO, spy):
        assert await resolve_safe_ip_async("example.com") == "93.184.216.34"
    assert spy.calls == ["example.com"]
    with patch(_GETADDRINFO, lambda host, *a, **k: [(2, 1, 6, "", ("10.0.0.1", 0))]):
        with pytest.raises(ValueError, match="non-public"):
            await resolve_safe_ip_async("internal.example")


@pytest.mark.asyncio
@pytest.mark.parametrize("form", ["127.1", "2130706433", "0x7f.1"])
async def test_inet_aton_loopback_forms_are_refused_by_the_post_resolution_check(form: str) -> None:
    """``ipaddress`` does not parse these, so they reach the resolver, which answers 127.0.0.1 like the real one."""
    calls: list = []

    def _real_like(host, *args, **kwargs):
        calls.append(host)
        return [(2, 1, 6, "", ("127.0.0.1", 0))]

    with patch(_GETADDRINFO, _real_like):
        with pytest.raises(ValueError, match="resolves to a non-public address: 127.0.0.1"):
            await resolve_safe_ip_async(form)
    assert calls == [form]


def _unresolvable(calls: list):
    """A getaddrinfo like the real one for a bracket-malformed name: it cannot resolve it."""

    def _resolve(host, *args, **kwargs):
        calls.append(host)
        raise socket.gaierror("name or service not known")

    return _resolve


@pytest.mark.asyncio
@pytest.mark.parametrize("host", _MALFORMED)
async def test_a_host_with_stray_brackets_is_not_a_literal_and_is_never_public(host: str) -> None:
    """Sync says not public; async hands it to the resolver (it is no literal) and is refused."""
    calls: list = []
    with patch(_GETADDRINFO, _unresolvable(calls)):
        assert not is_public_url(f"http://{host}/")
        calls.clear()
        with pytest.raises(ValueError):
            await resolve_safe_ip_async(host)
    assert calls == [host]


@pytest.mark.asyncio
async def test_the_refusal_names_the_bare_address_like_the_post_check() -> None:
    for host, bare in (("[::1]", "::1"), ("fe80::1%eth0", "fe80::1")):
        with pytest.raises(ValueError, match=f"resolves to a non-public address: {bare}$"):
            await resolve_safe_ip_async(host)


@pytest.mark.asyncio
@pytest.mark.parametrize("literal", _REFUSED + _PUBLIC + _MALFORMED)
async def test_sync_and_async_guards_agree_on_every_literal(literal: str) -> None:
    host = f"[{literal}]" if ":" in literal and not literal.startswith("[") else literal
    with patch(_GETADDRINFO, _unresolvable([])):
        try:
            await resolve_safe_ip_async(literal)
            async_verdict = True
        except ValueError:
            async_verdict = False
        assert is_public_url(f"http://{host}/") is async_verdict


@pytest.mark.asyncio
async def test_allow_private_still_allows_a_private_literal_but_not_a_hard_blocked_one() -> None:
    spy = _Spy()
    with patch(_GETADDRINFO, spy):
        assert await resolve_safe_ip_async("10.0.0.5", allow_private=True) == "10.0.0.5"
        with pytest.raises(ValueError, match="non-public"):
            await resolve_safe_ip_async("127.0.0.1", allow_private=True)
    assert spy.calls == []
