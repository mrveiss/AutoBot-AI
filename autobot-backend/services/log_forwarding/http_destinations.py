# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The HTTP destinations, all through the guarded shared client (#24415, Rule 8).

A destination's address is operator-configured, so it takes the connectors' instance-host policy: public
addresses, private ones only with ``AUTOBOT_CONNECTOR_PRIVATE_NETWORK_EGRESS``, never loopback or link-local,
and no redirects.
"""

from __future__ import annotations

import contextlib
import json
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Dict, List, Optional

import aiohttp

from autobot_shared.http_client import get_http_client
from knowledge.connectors.egress import instance_host_egress
from services.log_forwarding.base import DeliveryError, LogDestination, PartlyRejected
from services.log_forwarding.entry import ForwardedEntry
from services.log_forwarding.settings import SEND_TIMEOUT_S


class _HttpDestination(LogDestination):
    """A destination reached by HTTP."""

    @contextlib.asynccontextmanager
    async def _request(self, method: str, url: str, **kwargs: Any) -> AsyncIterator[aiohttp.ClientResponse]:
        async with get_http_client().tracked_request(
            method,
            url,
            guard_egress=instance_host_egress(),
            timeout=aiohttp.ClientTimeout(total=SEND_TIMEOUT_S),
            suppress_error_log=True,
            **kwargs,
        ) as response:
            yield response

    async def _status(self, method: str, url: str, **kwargs: Any) -> int:
        async with self._request(method, url, **kwargs) as response:
            return response.status

    async def _expect_ok(self, url: str, **kwargs: Any) -> None:
        status = await self._status("GET", url, **kwargs)
        if status != 200:
            raise DeliveryError(f"HTTP {status}")

    async def _post(self, url: str, accepted: tuple, **kwargs: Any) -> None:
        status = await self._status("POST", url, **kwargs)
        if status not in accepted:
            raise DeliveryError(f"HTTP {status}")

    def _base_url(self) -> str:
        if not self.config.url:
            raise DeliveryError("no address is set")
        return self.config.url.rstrip("/")

    def _basic_auth(self) -> Optional[aiohttp.BasicAuth]:
        if self.config.username and self.config.password:
            return aiohttp.BasicAuth(self.config.username, self.config.password)
        return None


class SeqDestination(_HttpDestination):
    """Seq log destination."""

    async def _deliver(self, entries: List[ForwardedEntry]) -> None:
        headers = {"Content-Type": "application/vnd.serilog.clef", "User-Agent": "AutoBot-LogForwarder/1.0"}
        if self.config.api_key:
            headers["X-Seq-ApiKey"] = self.config.api_key
        # CLEF format: one JSON per line
        payload = "\n".join(json.dumps(e.to_seq_format()) for e in entries) + "\n"
        await self._post(f"{self._base_url()}/api/events/raw", (200, 201), headers=headers, data=payload)

    async def _probe(self) -> None:
        await self._expect_ok(f"{self._base_url()}/api")


def _refused_entries(answer: Any, total: int) -> Optional[int]:
    """How many of ``total`` entries a bulk answer refused; None when it does not say."""
    if not isinstance(answer, dict) or not isinstance(answer.get("errors"), bool):
        return None
    if not answer["errors"]:
        return 0
    items = answer.get("items")
    if not isinstance(items, list) or len(items) != total:
        return None
    results = [next(iter(item.values()), None) if isinstance(item, dict) and item else None for item in items]
    refused = sum(1 for r in results if not (isinstance(r, dict) and r.get("status") in (200, 201)))
    return refused or None


class ElasticsearchDestination(_HttpDestination):
    """Elasticsearch log destination."""

    async def _deliver(self, entries: List[ForwardedEntry]) -> None:
        index = f"{self.config.index}-{datetime.now().strftime('%Y.%m.%d')}"
        lines = []
        for entry in entries:
            lines.append(json.dumps({"index": {"_index": index}}))
            lines.append(json.dumps(entry.to_elasticsearch_format()))
        await self._bulk("\n".join(lines) + "\n", len(entries))

    async def _bulk(self, payload: str, total: int) -> None:
        """One bulk request: it can be accepted as a whole and still refuse entries."""
        headers = {"Content-Type": "application/x-ndjson"}
        url = f"{self._base_url()}/_bulk"
        async with self._request("POST", url, headers=headers, auth=self._basic_auth(), data=payload) as response:
            if response.status not in (200, 201):
                raise DeliveryError(f"HTTP {response.status}")
            try:
                answer = await response.json(content_type=None)
            except Exception:  # cut off, or not JSON: what was taken is not known
                answer = None
        refused = _refused_entries(answer, total)
        if refused is None:
            raise PartlyRejected("the answer does not say which entries were taken", total)
        if refused == total:
            raise DeliveryError(f"all {total} entries were refused")  # none was taken: safe to send again
        if refused:
            raise PartlyRejected(f"{refused} of {total} entries were refused", refused)

    async def _probe(self) -> None:
        await self._expect_ok(f"{self._base_url()}/_cluster/health", auth=self._basic_auth())


def _loki_payload(entries: List[ForwardedEntry]) -> Dict[str, Any]:
    """One push body, its entries grouped into streams by source and level."""
    streams: Dict[tuple, list] = defaultdict(list)
    for entry in entries:
        streams[(entry.source, entry.level)].append([entry.loki_timestamp(), entry.message])
    return {
        "streams": [
            {"stream": {"source": source, "level": level}, "values": values}
            for (source, level), values in streams.items()
        ]
    }


class LokiDestination(_HttpDestination):
    """Grafana Loki log destination."""

    async def _deliver(self, entries: List[ForwardedEntry]) -> None:
        url = f"{self._base_url()}/loki/api/v1/push"
        await self._post(url, (200, 204), auth=self._basic_auth(), json=_loki_payload(entries))

    async def _probe(self) -> None:
        await self._expect_ok(f"{self._base_url()}/ready")


class WebhookDestination(_HttpDestination):
    """Generic webhook log destination."""

    async def _deliver(self, entries: List[ForwardedEntry]) -> None:
        self._base_url()
        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        payload = {
            "logs": [e.to_elasticsearch_format() for e in entries],
            "source": "AutoBot",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        await self._post(self.config.url, (200, 201, 202, 204), headers=headers, json=payload)

    async def _probe(self) -> None:
        # A webhook has no health endpoint, so a test is one real line.
        await self._deliver([ForwardedEntry.build("AutoBot log forwarding test", "Information", "LogForwarder", None)])
