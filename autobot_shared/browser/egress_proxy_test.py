# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every browser connection is judged at the address it is opened to (#16562).

No real network: names are answered by an injected resolver, and the injected dialer records the address the
proxy chose and connects it to a fake server on loopback.
"""

import asyncio
import ipaddress
import subprocess
import sys
from pathlib import Path

import pytest
import pytest_asyncio

from autobot_shared.browser.egress_proxy import ANSWER_WITHIN_HEADER, GUARD_HEADER, PORTS_MARKER, EgressProxy
from autobot_shared.url_safety import browser_target_allowed, resolve_egress_addresses

PUBLIC = "93.184.216.34"
NAMES = {
    "public.example": [PUBLIC],
    "intranet.example": ["10.1.2.3"],
    "mixed.example": [PUBLIC, "10.1.2.3"],
    "metadata.example": ["169.254.169.254"],
}
NOT_PUBLIC = [
    "http://127.0.0.1/",
    "http://[::1]/",
    "http://localhost/",
    "http://2130706433/",
    "http://10.0.0.5/admin",
    "http://[::ffff:127.0.0.1]/",
    "http://[fd00:ec2::254]/",
    "http://169.254.169.254/latest/meta-data/",
    "http://intranet.example/",
    "http://mixed.example/",
    "http://metadata.example/",
]


class Resolver:
    """Answers from a table; a list of lists answers differently on each lookup."""

    def __init__(self, table=None):
        self.table = dict(NAMES if table is None else table)
        self.lookups = []

    async def __call__(self, host, timeout):
        self.lookups.append(host)
        answer = self.table.get(host, [])
        if answer and isinstance(answer[0], list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        return [ipaddress.ip_address(text) for text in answer]


class Upstream:
    """A fake site: ``/redirect?to=`` answers 302, everything else echoes; CONNECT bytes are echoed too."""

    def __init__(self):
        self.heads = []
        self.dialled = []
        self.server = None

    async def start(self):
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)

    async def dial(self, address, port):
        self.dialled.append((address, port))
        return await asyncio.open_connection("127.0.0.1", self.server.sockets[0].getsockname()[1])

    async def _serve(self, reader, writer):
        first = await reader.read(4)
        if first == b"ping":
            writer.write(b"pong")
        else:
            head = first + await reader.readuntil(b"\r\n\r\n")
            self.heads.append(head.decode("iso-8859-1"))
            target = head.split(b" ")[1]
            if target.startswith(b"/redirect?to="):
                location = target.partition(b"=")[2]
                writer.write(b"HTTP/1.1 302 Found\r\nLocation: " + location + b"\r\nContent-Length: 0\r\n\r\n")
            else:
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        await writer.drain()
        writer.close()


@pytest_asyncio.fixture
async def site():
    upstream = Upstream()
    await upstream.start()
    yield upstream
    upstream.server.close()


@pytest_asyncio.fixture
async def proxies(site):
    """``make(internal=..., table=...)`` -> a running proxy over the fake site."""
    running = []

    async def make(*, internal=False, resolver=None):
        proxy = EgressProxy(internal=internal, resolve=resolver or Resolver(), dial=site.dial)
        await proxy.start()
        running.append(proxy)
        return proxy

    yield make
    for proxy in running:
        await proxy.close()


async def send(proxy, raw: bytes) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
    writer.write(raw)
    await writer.drain()
    try:
        return await asyncio.wait_for(reader.read(), 5)
    finally:
        writer.close()


def get(url: str, extra: str = "") -> bytes:
    return f"GET {url} HTTP/1.1\r\nHost: ignored.example\r\n{extra}\r\n".encode("ascii")


@pytest.mark.asyncio
async def test_a_public_request_is_carried_to_the_address_that_was_judged(site, proxies):
    proxy = await proxies()

    reply = await send(proxy, get("http://public.example:8080/a?b=1", "Proxy-Connection: keep-alive\r\n"))

    assert reply.startswith(b"HTTP/1.1 200 OK") and reply.endswith(b"ok")
    assert b"Connection: close" in reply
    assert site.dialled == [(PUBLIC, 8080)]
    assert site.heads[0].startswith("GET /a?b=1 HTTP/1.1\r\nHost: public.example:8080\r\n")
    assert "proxy-connection" not in site.heads[0].lower()


@pytest.mark.asyncio
async def test_the_stated_wait_is_not_forwarded_upstream(site, proxies):
    proxy = await proxies()

    await send(proxy, get("http://public.example/", f"{ANSWER_WITHIN_HEADER}: 5\r\n"))

    assert ANSWER_WITHIN_HEADER not in site.heads[0].lower()


@pytest.mark.asyncio
@pytest.mark.parametrize("target", NOT_PUBLIC)
async def test_a_redirect_from_a_public_site_to_a_non_public_address_is_refused(site, proxies, target):
    proxy = await proxies()
    redirect = await send(proxy, get(f"http://public.example/redirect?to={target}"))
    location = redirect.split(b"Location: ")[1].split(b"\r\n")[0].decode("ascii")

    refused = await send(proxy, get(location))  # the browser follows through the same proxy

    assert refused.startswith(b"HTTP/1.1 403") and f"{GUARD_HEADER}: refused".encode() in refused
    assert site.dialled == [(PUBLIC, 80)], "the redirect target must never be dialled"


@pytest.mark.asyncio
async def test_a_second_answer_cannot_change_what_was_judged(site, proxies):
    resolver = Resolver({"rebind.example": [[PUBLIC], ["10.1.2.3"]]})
    proxy = await proxies(resolver=resolver)

    first = await send(proxy, get("http://rebind.example/"))
    second = await send(proxy, get("http://rebind.example/"))

    assert first.startswith(b"HTTP/1.1 200")
    assert second.startswith(b"HTTP/1.1 403")
    assert site.dialled == [(PUBLIC, 80)]
    assert resolver.lookups == ["rebind.example", "rebind.example"], "one lookup per connection, then dial"


@pytest.mark.asyncio
async def test_a_tunnel_to_a_public_host_carries_bytes_both_ways(site, proxies):
    """HTTPS and WebSocket reach the proxy as CONNECT."""
    proxy = await proxies()
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)

    writer.write(b"CONNECT public.example:443 HTTP/1.1\r\nHost: public.example:443\r\n\r\n")
    assert await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5) == b"HTTP/1.1 200 Connection Established\r\n\r\n"
    writer.write(b"ping")

    assert await asyncio.wait_for(reader.read(), 5) == b"pong"
    assert site.dialled == [(PUBLIC, 443)]
    writer.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    [
        b"CONNECT intranet.example:443 HTTP/1.1\r\n\r\n",
        b"CONNECT 127.0.0.1:9222 HTTP/1.1\r\n\r\n",
        b"CONNECT [::1]:80 HTTP/1.1\r\n\r\n",
        b"CONNECT 169.254.169.254:80 HTTP/1.1\r\n\r\n",
        get("ws://intranet.example/socket", "Upgrade: websocket\r\nConnection: Upgrade\r\n"),
        get("http://intranet.example/frame.html"),
        get("http://intranet.example/pixel.png"),
    ],
)
async def test_subresources_frames_and_websockets_to_internal_addresses_are_refused(site, proxies, raw):
    proxy = await proxies()

    assert (await send(proxy, raw)).startswith(b"HTTP/1.1 403")
    assert site.dialled == []


@pytest.mark.asyncio
async def test_a_second_request_on_one_connection_is_not_forwarded(site, proxies):
    proxy = await proxies()

    await send(proxy, get("http://public.example/") + get("http://intranet.example/"))

    assert len(site.heads) == 1 and site.dialled == [(PUBLIC, 80)]


@pytest.mark.asyncio
async def test_all_connect_attempts_together_stay_within_the_callers_wait():
    tried = []

    async def silent(address, port):
        tried.append(address)
        await asyncio.sleep(60)

    many = Resolver({"slow.example": [PUBLIC] * 50})
    proxy = EgressProxy(resolve=many, dial=silent)
    await proxy.start()
    try:
        head = f"CONNECT slow.example:443 HTTP/1.1\r\n{ANSWER_WITHIN_HEADER}: 0.2\r\n\r\n".encode()
        answer = await asyncio.wait_for(send(proxy, head), 5)
    finally:
        await proxy.close()

    assert answer.startswith(b"HTTP/1.1 502")
    assert len(tried) < 50


@pytest.mark.asyncio
async def test_a_policy_that_cannot_answer_refuses(site, proxies):
    async def broken(host, timeout):
        raise RuntimeError("resolver is down")

    proxy = await proxies(resolver=broken)

    assert (await send(proxy, get("http://public.example/"))).startswith(b"HTTP/1.1 403")
    assert site.dialled == []


@pytest.mark.asyncio
async def test_the_internal_listener_serves_own_pages_and_shares_nothing_with_the_public_one(site, proxies):
    public, internal = await proxies(), await proxies(internal=True)

    assert (await send(internal, get("http://intranet.example/"))).startswith(b"HTTP/1.1 200")
    assert (await send(internal, get("http://127.0.0.1:8123/"))).startswith(b"HTTP/1.1 200")
    assert (await send(public, get("http://intranet.example/"))).startswith(b"HTTP/1.1 403")
    assert (await send(public, get("http://127.0.0.1:8123/"))).startswith(b"HTTP/1.1 403")


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["http://169.254.169.254/", "http://metadata.example/", "http://[fe80::1]/"])
async def test_link_local_and_metadata_are_refused_on_the_internal_listener_too(site, proxies, target):
    proxy = await proxies(internal=True)

    assert (await send(proxy, get(target))).startswith(b"HTTP/1.1 403")
    assert site.dialled == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    [
        get("http://public.example/"),
        get(f"http://{PUBLIC}/popup"),
        get("http://public.example/frame.html"),
        get("http://public.example/pixel.png"),
        get("ws://public.example/socket", "Upgrade: websocket\r\nConnection: Upgrade\r\n"),
        get("http://mixed.example/"),
        b"CONNECT public.example:443 HTTP/1.1\r\n\r\n",
        f"CONNECT {PUBLIC}:443 HTTP/1.1\r\n\r\n".encode("ascii"),
    ],
)
async def test_the_internal_listener_reaches_no_public_address(site, proxies, raw):
    """Pages, popups, frames, sub-resources and sockets of an internal context all arrive like this."""
    internal, public = await proxies(internal=True), await proxies()

    assert (await send(internal, raw)).startswith(b"HTTP/1.1 403")
    assert site.dialled == []
    if b"mixed" not in raw and not raw.startswith(b"CONNECT"):
        assert (await send(public, raw)).startswith(b"HTTP/1.1 200")


@pytest.mark.asyncio
async def test_a_redirect_from_an_internal_page_to_a_public_address_is_refused(site, proxies):
    proxy = await proxies(internal=True)
    redirect = await send(proxy, get("http://intranet.example/redirect?to=http://public.example/"))
    location = redirect.split(b"Location: ")[1].split(b"\r\n")[0].decode("ascii")

    assert (await send(proxy, get(location))).startswith(b"HTTP/1.1 403")
    assert site.dialled == [("10.1.2.3", 80)]


@pytest.mark.parametrize(
    ("address", "public", "internal"),
    [
        (PUBLIC, True, False),
        ("2606:4700::1111", True, False),
        ("::ffff:93.184.216.34", True, False),
        ("2001:0:4136:e378:8000:63bf:a247:27dd", False, False),
        ("100.64.0.1", False, True),
        ("192.0.0.192", False, False),
        ("fd20:ce::254", False, False),
        ("127.0.0.1", False, True),
        ("::1", False, True),
        ("10.0.0.1", False, True),
        ("fd12::1", False, True),
        ("169.254.169.254", False, False),
        ("fe80::1", False, False),
        ("fd00:ec2::254", False, False),
        ("100.100.100.200", False, False),
        ("168.63.129.16", False, False),
        ("::ffff:169.254.169.254", False, False),
        ("64:ff9b::a9fe:a9fe", False, False),
        ("0.0.0.0", False, False),
        ("224.0.0.1", False, False),
    ],
)
def test_the_browser_address_rule(address, public, internal):
    ip = ipaddress.ip_address(address)

    assert browser_target_allowed(ip) is public
    assert browser_target_allowed(ip, internal=True) is internal


@pytest.mark.asyncio
async def test_resolve_egress_addresses_refuses_an_unresolvable_name():
    with pytest.raises(ValueError):
        await resolve_egress_addresses("nowhere.example", resolve=Resolver())


def test_the_supervised_process_reports_its_ports_and_exits_with_its_parent():
    root = Path(__file__).resolve().parents[2]
    done = subprocess.run(
        [sys.executable, "-m", "autobot_shared.browser.egress_proxy", "--exit-with-stdin"],
        input="",
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=root,
        timeout=60,
        check=True,
    )

    assert PORTS_MARKER in done.stdout
