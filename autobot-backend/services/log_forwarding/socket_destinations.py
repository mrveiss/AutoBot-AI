# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The destinations that are not HTTP: syslog over UDP, TCP or TLS, and a file (#24415).

Syslog servers are usually on the same host or network, so private and loopback addresses are allowed.
Link-local and cloud metadata addresses never are, and with ``AUTOBOT_DISABLE_EXTERNAL_APIS`` on a public one
is refused like any other outbound traffic. A file destination writes only below the log directory's
``forwarded/`` folder.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import ssl
from pathlib import Path
from typing import List, Tuple
from urllib.parse import urlsplit

from autobot_shared.http_egress_guard import assert_switch_allows
from autobot_shared.log_dir import resolve_logs_dir
from autobot_shared.tls import MIN_TLS_VERSION
from autobot_shared.url_safety import is_link_local_or_metadata, resolve_url_addresses_async
from services.log_forwarding.base import DeliveryError, LogDestination
from services.log_forwarding.destination_config import SyslogProtocol
from services.log_forwarding.entry import ForwardedEntry
from services.log_forwarding.settings import SEND_TIMEOUT_S

SYSLOG_DEFAULT_PORT = 514  # the registered syslog port, used when the address names none
_MAX_DATAGRAM_BYTES = 65507  # the largest UDP payload over IPv4
_SYSLOG_PREFIXES = ("syslog://", "udp://", "tcp://", "tcp+tls://", "tls://")

#: Said by the API when a file destination's path is refused.
FILE_PATH_RULE = "a file destination writes only below the log directory's forwarded/ folder"


def parse_syslog_address(url: str) -> Tuple[str, int]:
    """Host and port of ``url``, with or without one of the syslog schemes."""
    for prefix in _SYSLOG_PREFIXES:
        url = url.removeprefix(prefix)
    parts = urlsplit(f"//{url}")
    if not parts.hostname:
        raise DeliveryError("the address names no host")
    return parts.hostname, parts.port or SYSLOG_DEFAULT_PORT


def forwarded_file_path(file_path: str) -> Path:
    """``file_path`` resolved below ``<logs>/forwarded``; raises ``DeliveryError`` when it leads out of it."""
    base = (resolve_logs_dir() / "forwarded").resolve()
    target = (base / file_path).resolve()
    if target == base or not target.is_relative_to(base):
        raise DeliveryError(FILE_PATH_RULE)
    return target


def _readable_certificate(path: str) -> str:
    """``path`` when it has no ``..`` part and is a readable file."""
    if ".." in Path(path).parts or not (Path(path).is_file() and os.access(path, os.R_OK)):
        raise DeliveryError("a certificate or key path is not a readable file")
    return path


class FileLogDestination(LogDestination):
    """File-based log destination."""

    def _append(self, text: str) -> None:
        if not self.config.file_path:
            raise DeliveryError("no file path is set")
        target = forwarded_file_path(self.config.file_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(text)

    async def _deliver(self, entries: List[ForwardedEntry]) -> None:
        text = "".join(json.dumps(e.to_elasticsearch_format()) + "\n" for e in entries)
        await asyncio.to_thread(self._append, text)

    async def _probe(self) -> None:
        await asyncio.to_thread(self._append, "")


class SyslogDestination(LogDestination):
    """Syslog destination supporting UDP, TCP, and TCP with SSL/TLS."""

    def _create_ssl_context(self) -> ssl.SSLContext:
        """Create SSL context for TLS connections; reads the certificate files, so not on the event loop."""
        context = ssl.create_default_context()
        # Reject the broken TLSv1/TLSv1_1 protocols (#12285); shared min version.
        context.minimum_version = MIN_TLS_VERSION
        if not self.config.ssl_verify:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        else:
            context.verify_mode = ssl.CERT_REQUIRED
        if self.config.ssl_ca_cert:
            context.load_verify_locations(_readable_certificate(self.config.ssl_ca_cert))
        if self.config.ssl_client_cert and self.config.ssl_client_key:
            context.load_cert_chain(
                certfile=_readable_certificate(self.config.ssl_client_cert),
                keyfile=_readable_certificate(self.config.ssl_client_key),
            )
        return context

    async def _address(self) -> Tuple[str, List[str], int]:
        """Host name, the addresses to dial (looked up once, IPv4 first) and port; refuses what is not allowed."""
        if not self.config.url:
            raise DeliveryError("no address is set")
        host, port = parse_syslog_address(self.config.url)
        url = f"tcp://[{host}]:{port}" if ":" in host else f"tcp://{host}:{port}"
        await assert_switch_allows(url)
        found = await resolve_url_addresses_async(url)
        if not found:
            raise DeliveryError("the host name does not resolve")
        if any(is_link_local_or_metadata(address) for address in found):
            raise DeliveryError("link-local and cloud metadata addresses are not allowed")
        return host, [str(address) for address in sorted(found, key=lambda a: a.version)], port

    async def _connect(self, host: str, addresses: List[str], port: int) -> asyncio.StreamWriter:
        context = None
        if self.config.syslog_protocol == SyslogProtocol.TCP_TLS:
            context = await asyncio.to_thread(self._create_ssl_context)
        for number, address in enumerate(addresses, 1):
            connecting = asyncio.open_connection(address, port, ssl=context, server_hostname=host if context else None)
            try:
                _, writer = await asyncio.wait_for(connecting, SEND_TIMEOUT_S)
                return writer
            except OSError:
                if number == len(addresses):
                    raise
        raise DeliveryError("the host name does not resolve")

    @staticmethod
    async def _close(writer: asyncio.StreamWriter) -> None:
        writer.close()
        with contextlib.suppress(OSError, TimeoutError):
            await asyncio.wait_for(writer.wait_closed(), SEND_TIMEOUT_S)

    async def _send_udp(self, entries: List[ForwardedEntry], address: str, port: int) -> None:
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(asyncio.DatagramProtocol, remote_addr=(address, port))
        try:
            for entry in entries:
                transport.sendto(entry.to_syslog_format().encode("utf-8")[:_MAX_DATAGRAM_BYTES])
        finally:
            transport.close()

    async def _deliver(self, entries: List[ForwardedEntry]) -> None:
        host, addresses, port = await self._address()
        if self.config.syslog_protocol == SyslogProtocol.UDP:
            await self._send_udp(entries, addresses[0], port)
            return
        writer = await self._connect(host, addresses, port)
        try:
            for entry in entries:
                message = entry.to_syslog_format().encode("utf-8")
                writer.write(f"{len(message)} ".encode("ascii") + message)  # RFC 5425 octet counting
                await asyncio.wait_for(writer.drain(), SEND_TIMEOUT_S)
        finally:
            await self._close(writer)

    async def _probe(self) -> None:
        host, addresses, port = await self._address()
        if self.config.syslog_protocol != SyslogProtocol.UDP:  # UDP has no reliable health check
            await self._close(await self._connect(host, addresses, port))
