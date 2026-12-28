# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where a knowledge connector's config and sync history live in Redis (Issue #1254)."""

import asyncio
import json
from typing import Any, Callable

from redis.exceptions import WatchError

from autobot_shared.redis_client import get_redis_client
from autobot_shared.redis_utils import decode_redis_value

_REDIS_KEY_PREFIX = "connector:"
_HISTORY_KEY_SUFFIX = ":history"
_MAX_ATTEMPTS = 5


def is_config_key(key: str) -> bool:
    """True for ``connector:<id>``, a connector's config record.

    Everything else kept under the prefix (history, job state, schedule, checkpoint, lease, time stamps) has a
    further ``:``, which a connector id never has.
    """
    return ":" not in key[len(_REDIS_KEY_PREFIX) :]


def _connector_key(connector_id: str) -> str:
    return "%s%s" % (_REDIS_KEY_PREFIX, connector_id)


def _history_key(connector_id: str) -> str:
    return "%s%s%s" % (_REDIS_KEY_PREFIX, connector_id, _HISTORY_KEY_SUFFIX)


async def _delete_connector_keys(connector_id: str) -> None:
    """Remove connector config and history from Redis (Issue #1254)."""
    redis = get_redis_client(database="knowledge")
    await asyncio.to_thread(redis.delete, _connector_key(connector_id), _history_key(connector_id))


def record_data(cfg: Any) -> dict:
    """The stored form of a ``ConnectorConfig``."""
    return {
        "connector_id": cfg.connector_id,
        "connector_type": cfg.connector_type,
        "name": cfg.name,
        "config": cfg.config,
        "enabled": cfg.enabled,
        "verification_mode": cfg.verification_mode,
        "schedule_cron": cfg.schedule_cron,
        "created_at": cfg.created_at.isoformat(),
        "last_sync_at": cfg.last_sync_at.isoformat() if cfg.last_sync_at else None,
        "include_patterns": cfg.include_patterns,
        "exclude_patterns": cfg.exclude_patterns,
        "tier": int(getattr(cfg, "tier", 0)),
        "auth_type": getattr(cfg, "auth_type", None),
        "max_concurrency": cfg.max_concurrency,
        "secret_id": cfg.secret_id,
        "owner_id": cfg.owner_id,
    }


async def read_connector_record(connector_id: str) -> dict | None:
    """The stored record, or None when there is none."""
    redis = get_redis_client(database="knowledge")
    raw = await asyncio.to_thread(redis.get, _connector_key(connector_id))
    return None if raw is None else json.loads(decode_redis_value(raw))


def _same_write(current: dict, written: dict) -> bool:
    """True when nobody changed the record since *written*; a finished sync's time does not count."""
    return {**current, "last_sync_at": None} == {**json.loads(json.dumps(written)), "last_sync_at": None}


def _change_if_unchanged(connector_id: str, written: dict, change: Callable[[dict], dict | None]) -> bool:
    """Replace (or, for None, delete) the record in one transaction, only while it is still *written*.

    False when it is gone or somebody else changed it: a deleted connector is never brought back. Blocking.
    """
    redis = get_redis_client(database="knowledge")
    key = _connector_key(connector_id)
    with redis.pipeline() as pipe:
        for _ in range(_MAX_ATTEMPTS):
            try:
                pipe.watch(key)
                raw = pipe.get(key)
                current = None if raw is None else json.loads(decode_redis_value(raw))
                if current is None or not _same_write(current, written):
                    pipe.unwatch()
                    return False
                record = change(current)
                pipe.multi()
                if record is None:
                    pipe.delete(key)
                else:
                    pipe.set(key, json.dumps(record, ensure_ascii=False))
                pipe.execute()
                return True
            except WatchError:
                continue
    return False


async def undo_record_write(connector_id: str, written: dict, previous: dict | None) -> bool:
    """Put *previous* back (None: there was no record), keeping the latest sync time (#23093)."""

    def restore(current: dict) -> dict | None:
        return None if previous is None else {**previous, "last_sync_at": current.get("last_sync_at")}

    return await asyncio.to_thread(_change_if_unchanged, connector_id, written, restore)


async def set_record_config(connector_id: str, written: dict, config: dict) -> bool:
    """Change only ``config`` of the record this request wrote (#23093)."""
    return await asyncio.to_thread(
        _change_if_unchanged, connector_id, written, lambda current: {**current, "config": config}
    )
