# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The OpenAI-compatible speech server an administrator names on the SLM: its address and model id (#23314).

This is the server that recognises speech. The one that speaks (#23066, ``speech_output_server.py``) is a setting
of its own, and takes its address rules, its file handling and its bounded answer from here, so a change to which
addresses are allowed is made in this module for both.

Installation-wide, like the recognition choice (#24187), and kept in a file of its own beside the choice file, which
the backend and the Celery worker both read and only this module writes. No address is built in, and no key is kept
here: a server that wants one has it in the secrets vault.

A server on this host or on a private network is not a public address, so the egress policy refuses it unless its
origin is internal. :func:`trusted_for_this_request` makes the one configured origin internal around one speech
request, for the task that sends it and no other, and only while every address it resolves to is loopback or
private. Nothing stays listed afterwards. A public address is never listed, so the public-only check and the
external-APIs switch apply to it as to any other. Plain ``http`` is for this host and private networks only.

A request connects to the addresses that were checked: :func:`checked_server` looks the name up once, and
:func:`at_checked_addresses` asks the shared client for one of those addresses, naming the host in the ``Host``
header and to TLS, so the certificate is still checked against the name.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Awaitable, Callable, Iterator, NamedTuple, Optional, TypeVar
from urllib.parse import urlsplit

import aiohttp
from yarl import URL

from autobot_shared.egress_allowlist import register_internal_origin_source, strict_origin
from autobot_shared.generated_file_output import exclusive_file_lock, write_atomically
from autobot_shared.http_egress_guard import EgressBlockedError
from autobot_shared.logging_manager import get_logger
from autobot_shared.url_safety import browser_target_allowed, resolve_egress_addresses, resolve_url_addresses_async
from services import speech_usage

logger = get_logger(__name__)
_Saved = TypeVar("_Saved")

#: The provider's id in the recognition choice.
SPEECH_SERVER_ID = "openai_compatible"
_FILE = "speech_server.json"
MAX_ADDRESS_LENGTH = 2048
MAX_MODEL_ID_LENGTH = 200
_ANSWER_CHUNK_BYTES = 65536


class SpeechServer(NamedTuple):
    base_url: str
    model_id: str


def _path() -> Path:
    from config import config_manager

    return Path(config_manager.config_dir) / _FILE


def clean_address(base_url: str) -> str:
    """*base_url* as it is saved: ``http(s)://host[:port][/path]`` with no user name, query or fragment.

    A trailing ``/v1`` is dropped: the provider adds it. ``ValueError`` for anything else.
    """
    address = base_url.strip().rstrip("/").removesuffix("/v1")
    if len(address) > MAX_ADDRESS_LENGTH:
        raise ValueError("The speech server's address is too long")
    plain = "?" not in address and "#" not in address and strict_origin(address) is not None
    if not plain or urlsplit(address).scheme.lower() not in ("http", "https"):
        raise ValueError("The speech server's address is not a plain http or https address")
    return address


def clean_server(base_url: str, model_id: str) -> Optional[SpeechServer]:
    """The server as it is saved; None when both are blank. ``ValueError`` for anything else that is not one."""
    address, model = base_url.strip().rstrip("/").removesuffix("/v1"), model_id.strip()
    if not address and not model:
        return None
    if not model or len(model) > MAX_MODEL_ID_LENGTH:
        raise ValueError("A speech server needs an address and a model id")
    return SpeechServer(clean_address(base_url), model)


def read_saved(path: Path, parse: Callable[[dict], Optional[_Saved]]) -> Optional[_Saved]:
    """*parse* of the server file at *path*; None when there is none or it cannot be read. BLOCKING file read."""
    try:
        with open(path, encoding="utf-8") as handle:
            return parse(json.load(handle))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.error("The saved speech server in %s could not be read: %s", path.name, type(exc).__name__)
        return None


def write_saved(path: Path, value: dict) -> None:
    """Replace the server file at *path* in one step, for every process at once. BLOCKING."""
    with exclusive_file_lock(path):
        write_atomically(path, json.dumps(value) + "\n")


def read_server() -> Optional[SpeechServer]:
    """The saved server, None when there is none or the file cannot be read. BLOCKING file read."""
    return read_saved(_path(), lambda saved: clean_server(saved["base_url"], saved["model_id"]))


def save_server(server: Optional[SpeechServer]) -> None:
    """Replace the saved server; None clears it. BLOCKING."""
    value = {"base_url": server.base_url, "model_id": server.model_id} if server else {"base_url": "", "model_id": ""}
    write_saved(_path(), value)


#: ``(origin, task)`` of the speech request being sent; None outside one.
_TRUSTED: ContextVar[Optional[tuple[str, Optional[asyncio.Task]]]] = ContextVar("speech_server_origin", default=None)


def _trusted_origins() -> tuple[str, ...]:
    """The internal-origin source, read on every check and never cached: memory only, as its contract requires.

    A task or thread started during the request inherits the context, so the owning task is compared too.
    """
    trusted = _TRUSTED.get()
    if trusted is None:
        return ()
    try:
        task = asyncio.current_task()
    except RuntimeError:  # a synchronous check on a thread with no loop
        return ()
    return (trusted[0],) if task is trusted[1] else ()


async def is_private(base_url: str) -> bool:
    """True when every address of *base_url* is loopback or private; not for link-local or cloud metadata."""
    addresses = await resolve_url_addresses_async(base_url)
    return bool(addresses) and all(browser_target_allowed(ip, internal=True) for ip in addresses)


async def needs_https(base_url: str) -> bool:
    """True when *base_url* is ``http`` and is known to reach beyond this host and private networks."""
    if urlsplit(base_url).scheme.lower() != "http":
        return False
    if not await resolve_url_addresses_async(base_url):
        return False  # not known yet: refused at use
    return not await is_private(base_url)


class CheckedServer(NamedTuple):
    """A server's address, and the addresses its name led to when it was checked."""

    base_url: str
    addresses: tuple[str, ...]
    private: bool


async def checked_server(base_url: str) -> Optional[CheckedServer]:
    """*base_url* judged from ONE lookup. None: neither private nor ``https``, so nothing may be sent to it.

    :class:`EgressBlockedError` for an ``https`` name that does not resolve, or not to public addresses alone.
    """
    found = await resolve_url_addresses_async(base_url)
    private = bool(found) and all(browser_target_allowed(ip, internal=True) for ip in found)
    if not private:
        if urlsplit(base_url).scheme.lower() != "https":
            return None
        await _refuse_unless_public(urlsplit(base_url).hostname or "", found)
    return CheckedServer(base_url, tuple(str(ip) for ip in found), private)


async def _refuse_unless_public(host: str, found: list) -> None:
    """The public-only rules for *host* on the addresses *found*, its name included (``.internal``, ``.lan``).

    The egress guard sees only the address being asked, so the name is judged here, with no second lookup.
    """

    async def already_found(_host: str, _timeout: float) -> list:
        return found

    try:
        await resolve_egress_addresses(host, resolve=already_found)
    except ValueError as exc:
        raise EgressBlockedError("The speech server's address is not allowed or does not resolve") from exc


_Answer = TypeVar("_Answer")


async def at_checked_addresses(
    server: CheckedServer, path: str, headers: dict, attempt: Callable[[str, dict], Awaitable[_Answer]]
) -> _Answer:
    """``attempt(url, request_arguments)`` at each checked address in turn, until one takes a connection.

    Only a failure to connect, refused or timed out while connecting, moves on: nothing was sent then.
    """
    *earlier, last = server.addresses
    for address in earlier:
        try:
            return await _at_address(server, address, path, headers, attempt)
        except (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError):  # never a total or read timeout
            speech_usage.not_sent()
            continue
    return await _at_address(server, last, path, headers, attempt)


async def _at_address(
    server: CheckedServer, address: str, path: str, headers: dict, attempt: Callable[[str, dict], Awaitable[_Answer]]
) -> _Answer:
    named = URL(server.base_url)
    url = str(named.with_host(address)) + path
    arguments: dict = {"headers": {**headers, "Host": named.host_port_subcomponent}}
    if named.scheme == "https":
        arguments["server_hostname"] = named.raw_host
    with trusted_for_this_request(url, server.private):
        return await attempt(url, arguments)


async def read_bounded(response: aiohttp.ClientResponse, limit: int) -> Optional[bytes]:
    """The body of *response*; None once it is longer than *limit* bytes."""
    body = bytearray()
    async for chunk in response.content.iter_chunked(_ANSWER_CHUNK_BYTES):
        body += chunk
        if len(body) > limit:
            return None
    return bytes(body)


@contextmanager
def trusted_for_this_request(base_url: str, private: bool) -> Iterator[None]:
    """Within the block, this task's egress checks take a *private* server's origin as internal."""
    origin = strict_origin(base_url) if private else None
    if origin is None:
        yield
        return
    token = _TRUSTED.set((origin, asyncio.current_task()))
    try:
        yield
    finally:
        _TRUSTED.reset(token)


register_internal_origin_source(_trusted_origins)
