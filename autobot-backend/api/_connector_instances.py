# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The live connector instance each worker keeps, rebuilt when the connector's settings or credential change.

A connector class copies its address and credential when it is built, so a new config needs a new instance.
Configs are compared as a whole and no value is logged.
"""

import dataclasses
from typing import Any, Callable

from api._connector_sync_claim import ConnectorChangeRefused, read_pair
from autobot_shared.auth import OAuthRefreshAuth
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.time_utils import now_utc
from knowledge.connectors.models import ConnectorConfig
from knowledge.connectors.registry import ConnectorRegistry

logger = get_logger(__name__)


def _same_settings(held: ConnectorConfig, wanted: ConnectorConfig) -> bool:
    """True when nothing but the last sync time differs."""
    return dataclasses.replace(held, last_sync_at=None) == dataclasses.replace(wanted, last_sync_at=None)


async def load_or_create_instance(cfg: ConnectorConfig):
    """The registered instance built from *cfg*; a new one when there is none or its settings differ."""
    existing = ConnectorRegistry.get(cfg.connector_id)
    if existing is not None and _same_settings(existing.config, cfg):
        existing.config = cfg
        return existing
    instance = await ConnectorRegistry.create(cfg)
    ConnectorRegistry.add_instance(instance)
    return instance


async def drop_if_deleted(connector_id: str, load: Callable) -> bool:
    """True, with the instance dropped, when the record went while the instance was being built (#24171)."""
    if await load(connector_id) is not None:
        return False
    ConnectorRegistry.remove_instance(connector_id)
    return True


async def refresh_instance(connector_id: str, load: Callable, merge: Callable, record_failure: Callable) -> None:
    """Bring this worker's instance up to the stored record and credential (before a scheduled sync).

    Raises ``ConnectorSyncBusy`` while the connector is being changed, ``ConnectorSyncUnavailable`` without Redis.
    Any other failure is recorded as a failed sync through *record_failure* and raised again (#24171).
    """
    started_at, stage = now_utc(), "loading its credentials"
    try:
        cfg = await read_pair(connector_id, load, merge)
        if cfg is None:
            ConnectorRegistry.remove_instance(connector_id)
            return
        stage = "starting the connector"
        await load_or_create_instance(cfg)
        await drop_if_deleted(connector_id, load)
    except ConnectorChangeRefused as exc:
        raise (exc.__cause__ or exc) from None
    except Exception:
        await record_failure(connector_id, started_at, stage)
        raise


async def rebuild_after_edit(cfg: Any, merge: Callable) -> None:
    """Give this worker's instance, if it has one, the edited settings and credential.

    An OAuth record is left to the next load: its token may come from the provider, too slow for an edit (#24171).
    """
    existing = ConnectorRegistry.get(cfg.connector_id)
    if existing is None or cfg.auth_type == OAuthRefreshAuth.__name__:
        return
    klass = ConnectorRegistry.get_registered_class(cfg.connector_type)
    try:
        await load_or_create_instance(await merge(cfg, klass.auth_schema() if klass else None))
    except Exception as exc:
        # The instance keeps its old config, so the next load builds again and reports a failure (#24171).
        logger.warning("Connector %s is rebuilt on its next use: %s", cfg.connector_id, describe_failure(exc))
