# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
A2A Agent Card Fetcher Service (Issues #962, #963).

Periodically fetches /.well-known/agent.json from:
  - Fleet backend nodes (port 8443 HTTPS) — stored in Node.extra_data
  - External registered agents — stored in ExternalAgent.card_data

Public API:
  fetch_card_for_node(node_id)           → dict | None
  fetch_card_for_external(agent_id)      → dict | None
  start_card_refresh_task(interval)      → asyncio.Task
"""

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Dict

from autobot_shared.env_utils import env_flag
from autobot_shared.http_client import get_http_client
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.service_url import service_url
from autobot_shared.time_utils import utc_timestamp

logger = logging.getLogger(__name__)

# TLS verification for A2A card fetches from internal backend nodes.
# Set AUTOBOT_SKIP_TLS_VERIFY=true ONLY in dev/test with self-signed certs (#2852).
_VERIFY_TLS = not env_flag("AUTOBOT_SKIP_TLS_VERIFY")

# Only nodes with this role expose the A2A endpoint
_A2A_ROLE = "backend"
_A2A_PORT = 8443
_WELL_KNOWN_PATH = "/.well-known/agent.json"
_FETCH_TIMEOUT = 10  # seconds
_REFRESH_INTERVAL = 300  # 5 minutes


async def _fetch_one(ip_address: str) -> Dict[str, Any] | None:
    """
    Fetch the A2A agent card from a single node.

    Returns the parsed JSON dict, or None on any error.
    """
    import ssl

    import aiohttp

    url = service_url(ip_address, _A2A_PORT, tls=True, path=_WELL_KNOWN_PATH)
    ssl_ctx = ssl.create_default_context()
    if not _VERIFY_TLS:
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE
    try:
        timeout = aiohttp.ClientTimeout(total=_FETCH_TIMEOUT)
        # #13134: pooled client instead of a per-call ClientSession. ssl= and
        # timeout= are per-request kwargs the pooled session forwards as-is.
        async with get_http_client().tracked_request("GET", url, ssl=ssl_ctx, timeout=timeout) as resp:
            if resp.status == 200:
                return await resp.json(content_type=None)
            logger.debug("A2A card HTTP %s from %s", resp.status, ip_address)
            return None
    except Exception as exc:
        logger.debug("A2A card fetch failed for %s: %s", ip_address, exc)
        return None


async def _store_card(db, node, card: Dict[str, Any] | None) -> None:
    """Persist the fetched card into Node.extra_data."""
    from sqlalchemy import update

    from models.database import Node

    extra = dict(node.extra_data or {})
    extra["a2a_card"] = card
    extra["a2a_card_fetched_at"] = utc_timestamp()
    await db.execute(update(Node).where(Node.node_id == node.node_id).values(extra_data=extra))
    await db.commit()


async def fetch_card_for_node(node_id: str) -> Dict[str, Any] | None:
    """
    Fetch and store the A2A card for a single node by node_id.

    Returns the card dict on success, None otherwise.
    """
    from sqlalchemy import select

    from models.database import Node
    from services.database import db_service

    async with db_service.session() as db:
        result = await db.execute(select(Node).where(Node.node_id == node_id))
        node = result.scalar_one_or_none()
        if node is None:
            logger.warning("A2A card fetch: node %s not found", node_id)
            return None

        roles = node.roles or []
        if _A2A_ROLE not in roles:
            logger.debug("Node %s has no '%s' role, skipping", node_id, _A2A_ROLE)
            return None

        card = await _fetch_one(node.ip_address)
        await _store_card(db, node, card)
        return card


async def _refresh_all_backend_nodes() -> None:
    """Fetch A2A cards for every online backend node."""
    from sqlalchemy import select

    from models.database import Node
    from services.database import db_service

    async with db_service.session() as db:
        result = await db.execute(select(Node).where(Node.status.in_(["online", "enrolled"])))
        nodes = result.scalars().all()

    backend_nodes = [n for n in nodes if _A2A_ROLE in (n.roles or [])]
    if not backend_nodes:
        return

    logger.debug("Refreshing A2A cards for %d backend node(s)", len(backend_nodes))
    tasks = [fetch_card_for_node(n.node_id) for n in backend_nodes]
    await asyncio.gather(*tasks, return_exceptions=True)


def _build_external_agent_ssl_ctx(ssl_verify: bool):
    """Helper for fetch_card_for_external. Ref: #1088."""
    import ssl

    ssl_ctx = ssl.create_default_context()
    ssl_ctx.check_hostname = False
    if not ssl_verify:
        ssl_ctx.verify_mode = ssl.CERT_NONE
    return ssl_ctx


def _build_external_agent_headers(api_key: str | None, agent_id: int) -> Dict[str, str]:
    """Helper for fetch_card_for_external. Ref: #1088."""
    headers: Dict[str, str] = {}
    if api_key:
        try:
            from services.encryption import decrypt_data

            headers["Authorization"] = f"Bearer {decrypt_data(api_key)}"
        except Exception as exc:
            logger.warning("Could not decrypt api_key for agent %s: %s", agent_id, describe_failure(exc))
    return headers


async def _fetch_external_agent_card(url: str, ssl_ctx, headers: Dict[str, str], agent_id: int):
    """Helper for fetch_card_for_external. Ref: #1088."""
    import aiohttp

    card = None
    error_msg = None
    try:
        timeout = aiohttp.ClientTimeout(total=_FETCH_TIMEOUT)
        # #13134: pooled client instead of a per-call ClientSession.
        async with get_http_client().tracked_request("GET", url, ssl=ssl_ctx, headers=headers, timeout=timeout) as resp:
            if resp.status == 200:
                card = await resp.json(content_type=None)
            else:
                error_msg = f"HTTP {resp.status}"
    except Exception as exc:
        error_msg = str(exc)
        logger.debug("External agent %s card fetch failed: %s", agent_id, exc)
    return card, error_msg


async def fetch_card_for_external(agent_id: int) -> Dict[str, Any] | None:
    """
    Fetch and store the A2A card for an ExternalAgent by its DB id.

    Respects the agent's ssl_verify flag.  Decrypts api_key if present.
    Returns the card dict on success, None otherwise.
    """
    from sqlalchemy import select, update

    from models.database import ExternalAgent
    from services.database import db_service

    async with db_service.session() as db:
        result = await db.execute(select(ExternalAgent).where(ExternalAgent.id == agent_id))
        agent = result.scalar_one_or_none()
        if agent is None:
            logger.warning("External agent %s not found", agent_id)
            return None

        url = agent.base_url.rstrip("/") + _WELL_KNOWN_PATH
        headers = _build_external_agent_headers(agent.api_key, agent_id)
        ssl_ctx = _build_external_agent_ssl_ctx(agent.ssl_verify)

        card, error_msg = await _fetch_external_agent_card(url, ssl_ctx, headers, agent_id)

        now = datetime.now(timezone.utc)
        await db.execute(
            update(ExternalAgent)
            .where(ExternalAgent.id == agent_id)
            .values(
                card_data=card,
                card_fetched_at=now,
                card_error=error_msg if card is None else None,
                verified=(card is not None),
            )
        )
        await db.commit()
        return card


async def _refresh_all_external_agents() -> None:
    """Re-fetch cards for every enabled ExternalAgent."""
    from sqlalchemy import select

    from models.database import ExternalAgent
    from services.database import db_service

    async with db_service.session() as db:
        result = await db.execute(select(ExternalAgent).where(ExternalAgent.enabled.is_(True)))
        agents = result.scalars().all()

    if not agents:
        return

    logger.debug("Refreshing A2A cards for %d external agent(s)", len(agents))
    tasks = [fetch_card_for_external(a.id) for a in agents]
    await asyncio.gather(*tasks, return_exceptions=True)


async def _card_refresh_loop(interval: int) -> None:
    """Background loop — runs forever until cancelled."""
    logger.info("A2A card refresh loop started (interval=%ds)", interval)
    while True:
        try:
            await _refresh_all_backend_nodes()
            await _refresh_all_external_agents()
        except Exception as exc:
            logger.error("A2A card refresh error: %s", exc)
        await asyncio.sleep(interval)


def start_card_refresh_task(interval: int = _REFRESH_INTERVAL) -> asyncio.Task:
    """
    Start the A2A card refresh background task.

    Args:
        interval: Seconds between full-fleet refresh runs.

    Returns:
        The asyncio Task object (cancel it on shutdown).
    """
    return asyncio.create_task(_card_refresh_loop(interval))
