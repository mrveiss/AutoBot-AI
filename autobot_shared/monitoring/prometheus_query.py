# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Canonical async PromQL client for AutoBot backend services.

Provides these helpers:
- ``query_instant``      — instant PromQL (Prometheus /api/v1/query)
- ``query_range``        — range PromQL  (Prometheus /api/v1/query_range), flattened points
- ``query_range_series`` — the same range query, per-series (the Prometheus MCP server's, #18964)

Both helpers degrade gracefully: any network / parse error returns an empty
result rather than raising so callers can return empty data to the frontend.

Prometheus host: ``ssot_config.vm.main`` (the backend VM, which is where the
``autobot-prometheus`` container runs per docker-compose.yml).  ``prometheus_mcp.py``
previously used ``vm.redis`` by mistake; that fork was retired and migrated onto
this client in #10303.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List

import aiohttp

from autobot_shared.http_client import get_http_client
from autobot_shared.logging_manager import get_logger
from autobot_shared.service_url import service_url
from autobot_shared.ssot_config import get_config

logger = get_logger(__name__)

_ssot = get_config()
_PROMETHEUS_BASE = service_url(_ssot.vm.main, _ssot.port.prometheus)

_INSTANT_TIMEOUT = aiohttp.ClientTimeout(total=10)
_RANGE_TIMEOUT = aiohttp.ClientTimeout(total=30)


async def query_instant(promql: str, base_url: str | None = None) -> Dict[str, Any] | None:
    """Execute an instant PromQL query.

    Args:
        promql: PromQL expression.
        base_url: Prometheus base URL; defaults to the SSOT backend-VM address. The
            standalone Prometheus MCP server passes its ``AUTOBOT_PROMETHEUS_URL`` (#18964).

    Returns:
        Prometheus ``data`` dict (``{"resultType": ..., "result": [...]}``),
        or ``None`` on failure / empty response.
    """
    try:
        http_client = get_http_client()
        async with await http_client.get(
            f"{base_url or _PROMETHEUS_BASE}/api/v1/query",
            params={"query": promql},
            timeout=_INSTANT_TIMEOUT,
        ) as resp:
            if resp.status != 200:
                logger.warning("Prometheus instant query HTTP %s for %r", resp.status, promql)
                return None
            body = await resp.json()
            if body.get("status") != "success":
                logger.warning("Prometheus instant query non-success for %r: %s", promql, body.get("error"))
                return None
            return body.get("data")
    except aiohttp.ClientError as exc:
        logger.warning("Prometheus unreachable (instant): %s", exc)
        return None
    except Exception as exc:
        logger.error("Unexpected error in query_instant: %s", exc)
        return None


async def query_range_series(
    promql: str,
    hours: float,
    step: str = "5m",
    base_url: str | None = None,
) -> List[Dict[str, Any]] | None:
    """Execute a range PromQL query over the last *hours* hours, unflattened.

    Args:
        promql: PromQL expression.
        hours: Look-back window in hours (fractional for sub-hour windows).
        step: Resolution step (e.g. ``"5m"``, ``"1m"``).
        base_url: Prometheus base URL; defaults to the SSOT backend-VM address. The
            standalone Prometheus MCP server passes its ``AUTOBOT_PROMETHEUS_URL`` (#18964).

    Returns:
        Prometheus ``data.result`` list (``[{"metric": {...}, "values": [[ts, val], ...]}]``),
        or ``None`` on failure.
    """
    try:
        end = datetime.now(timezone.utc).timestamp()
        params = {"query": promql, "start": end - hours * 3600, "end": end, "step": step}
        async with await get_http_client().get(
            f"{base_url or _PROMETHEUS_BASE}/api/v1/query_range",
            params=params,
            timeout=_RANGE_TIMEOUT,
        ) as resp:
            if resp.status != 200:
                logger.warning("Prometheus range query HTTP %s for %r", resp.status, promql)
                return None
            body = await resp.json()
            if body.get("status") != "success":
                logger.warning("Prometheus range query non-success for %r: %s", promql, body.get("error"))
                return None
            return body.get("data", {}).get("result", [])
    except aiohttp.ClientError as exc:
        logger.warning("Prometheus unreachable (range): %s", exc)
        return None
    except Exception as exc:
        logger.error("Unexpected error in query_range_series: %s", exc)
        return None


def _flatten_series(series_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Flatten range series into ``{"timestamp", "value", "labels"}`` points."""
    return [
        {
            "timestamp": datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat(),
            "value": float(val),
            "labels": series.get("metric", {}),
        }
        for series in series_list
        for ts, val in series.get("values", [])
    ]


async def query_range(
    promql: str,
    hours: float,
    step: str = "5m",
    base_url: str | None = None,
) -> List[Dict[str, Any]]:
    """Execute a range PromQL query over the last *hours* hours.

    Args:
        promql: PromQL expression.
        hours: Look-back window in hours.
        step:  Resolution step (e.g. ``"5m"``, ``"1m"``).
        base_url: Prometheus base URL; defaults to the SSOT backend-VM address.

    Returns:
        List of ``{"timestamp": ISO-str, "value": float, "labels": dict}``
        points, or ``[]`` on failure.
    """
    try:
        return _flatten_series(await query_range_series(promql, hours, step, base_url) or [])
    except Exception as exc:
        logger.error("Unexpected error in query_range: %s", exc)
        return []


async def list_metric_names() -> List[str]:
    """Return all metric names known to Prometheus (``__name__`` label values).

    Degrades to ``[]`` on any failure, like the query helpers.
    """
    try:
        http_client = get_http_client()
        async with await http_client.get(
            f"{_PROMETHEUS_BASE}/api/v1/label/__name__/values",
            timeout=_INSTANT_TIMEOUT,
        ) as resp:
            if resp.status != 200:
                logger.warning("Prometheus label-values HTTP %s", resp.status)
                return []
            body = await resp.json()
            if body.get("status") != "success":
                # #10726: was silent; now observable so callers know metric names are stale.
                logger.warning(
                    "Prometheus label-values non-success: status=%r error=%r",
                    body.get("status"),
                    body.get("error"),
                )
                return []
            return body.get("data", [])
    except aiohttp.ClientError as exc:
        logger.warning("Prometheus unreachable (label-values): %s", exc)
        return []
    except Exception as exc:
        logger.error("Unexpected error in list_metric_names: %s", exc)
        return []
