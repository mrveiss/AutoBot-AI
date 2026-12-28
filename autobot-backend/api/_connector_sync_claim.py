# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The API's side of the per-connector leases: the Sync button's (#20556) and the one for changes (#23093).

The route takes the lease before answering, not the job after it, so the answer says whether this
run will happen.
"""

import asyncio
import functools
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Callable

from fastapi import HTTPException

from autobot_shared.auth import OAuthRefreshAuth
from autobot_shared.env_utils import env_float_clamped
from autobot_shared.leader_lease import LeaderLease
from autobot_shared.logging_manager import get_logger
from knowledge.connectors.registry import ConnectorRegistry
from knowledge.connectors.sync_lease import (
    ConnectorSyncBusy,
    ConnectorSyncUnavailable,
    claim_connector_sync,
    claim_connector_write,
    holding_connector_sync,
)

logger = get_logger(__name__)

# How long a read waits for another holder of the write lease: a read holds it only for a moment.
_READ_WAIT_S = env_float_clamped("AUTOBOT_CONNECTOR_READ_WAIT_SECONDS", 1.0, positive_finite=True, max_v=5.0)
_READ_RETRY_S = 0.1


async def claim_or_refuse(connector_id: str) -> LeaderLease:
    try:
        return await claim_connector_sync(connector_id)
    except ConnectorSyncBusy as exc:
        raise HTTPException(status_code=409, detail="This connector is already syncing") from exc
    except ConnectorSyncUnavailable as exc:
        raise HTTPException(status_code=503, detail="Sync is unavailable: Redis cannot be reached") from exc


async def run_claimed_sync(run, connector_id: str, lease: LeaderLease, incremental: bool) -> None:
    """Run under the lease the route claimed, if this run still owns it once it starts.

    The start can lag the claim past the lease's lifetime, so ownership is refreshed first: an
    owner-checked extend, never a fresh SET. A key that has lapsed, changed hands, or can't be
    checked means no run, and the key is left alone (another run may hold it now).
    """
    if await lease.hold_or_refresh() is not True:
        logger.warning("Connector %s did not sync: its claimed lease is gone or can't be checked", connector_id)
        return
    async with holding_connector_sync(lease):
        await run(connector_id, incremental)


class ConnectorChangeRefused(HTTPException):
    """The write lease could not be taken: the connector is being changed, or Redis cannot be reached."""


@asynccontextmanager
async def connector_write_lease(connector_id: str) -> AsyncIterator[None]:
    """One change at a time per connector, so a delete cannot fall between a record and its credential (#23093)."""
    try:
        lease = await claim_connector_write(connector_id)
    except ConnectorSyncBusy as exc:
        raise ConnectorChangeRefused(status_code=409, detail="This connector is being changed; try again") from exc
    except ConnectorSyncUnavailable as exc:
        raise ConnectorChangeRefused(status_code=503, detail="The connector is unavailable: Redis is down") from exc
    async with holding_connector_sync(lease):
        yield


async def _while_held(attempt: Callable) -> Any:
    """Run *attempt*, trying again for a moment while somebody else holds the write lease."""
    deadline = time.monotonic() + _READ_WAIT_S
    while True:
        try:
            return await attempt()
        except ConnectorChangeRefused as exc:
            if exc.status_code != 409 or time.monotonic() >= deadline:
                raise
        await asyncio.sleep(_READ_RETRY_S)


async def read_pair(connector_id: str, load: Callable, merge: Callable) -> Any:
    """The connector's record with its credential, both from the same side of any edit; None when there is none.

    The write lease covers the two reads only. An OAuth token is resolved after it, since that may call the provider.
    A lease that is held is retried for a moment before the read is refused.
    """
    return await _while_held(functools.partial(_read_once, connector_id, load, merge))


async def _read_once(connector_id: str, load: Callable, merge: Callable) -> Any:
    async with connector_write_lease(connector_id):
        cfg = await load(connector_id)
        if cfg is None:
            return None
        klass = ConnectorRegistry.get_registered_class(cfg.connector_type)
        auth_cls = klass.auth_schema() if klass else None
        if cfg.auth_type != OAuthRefreshAuth.__name__:
            return await merge(cfg, auth_cls)
    return await merge(cfg, auth_cls)


async def _pass_write_lease(connector_id: str) -> None:
    async with connector_write_lease(connector_id):
        pass


async def refuse_while_changing(connector_id: str, lease: LeaderLease) -> None:
    """The Sync button's refusal while the connector is being changed; the sync lease is given back."""
    try:
        await _while_held(functools.partial(_pass_write_lease, connector_id))
    except ConnectorChangeRefused:
        await lease.release()
        raise


def one_write_per_connector(route):
    """Run a route that takes ``connector_id`` under :func:`connector_write_lease`."""

    @functools.wraps(route)
    async def wrapper(connector_id: str, *args, **kwargs):
        async with connector_write_lease(connector_id):
            return await route(connector_id, *args, **kwargs)

    return wrapper
