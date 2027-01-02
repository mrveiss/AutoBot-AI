# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a connector notes in Redis about the sources it has read, so that a run reads only what it must.

* The checkpoint (#8146): the sources read since the last run without an error. The next run leaves them
  out. Each has the version that was read, so a source that changed since then is read again (#24183). A source
  without a version is marked with the time instead, and left out only for ``UNVERSIONED_MARK_SECONDS`` (#24392).
* The last-modified time of each source (#12659), by which a connector finds what changed. It is written
  when the source's text is stored: a source whose reading failed is found again by the next run (#24189).
"""

from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Dict, Iterator, Mapping

from autobot_shared.env_registry_connectors import UNVERSIONED_MARK_BOUNDS_SECONDS, UNVERSIONED_MARK_DEFAULT_SECONDS
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.redis_utils import decode_redis_value
from knowledge.connectors.models import ChangeInfo, ConnectorConfig

# Issue #8146: Checkpoint TTL — 24h prevents stale state on repeated crash loops.
_CHECKPOINT_TTL_SECONDS = 86400

# Issue #12659: TTL for per-source last-modified timestamps (_store_ts()/_load_ts()).
_TS_REDIS_TTL_SECONDS = 86400 * 30  # 30 days

# Issue #24392: how long the mark of a source without a version counts. Nothing tells whether it changed.
UNVERSIONED_MARK_SECONDS = env_int_clamped(
    "AUTOBOT_CONNECTOR_UNVERSIONED_MARK_SECONDS", UNVERSIONED_MARK_DEFAULT_SECONDS, *UNVERSIONED_MARK_BOUNDS_SECONDS
)
#: Starts the stored value of such a mark, before the time it was written. No version holds a NUL.
_UNVERSIONED = "\x00"

_noted_ts: ContextVar[Dict[str, str] | None] = ContextVar("connector_noted_ts", default=None)


def was_read(change: ChangeInfo, checkpoint: Mapping[str, str]) -> bool:
    """Whether this version of the source was read already. A source without versions counts as unchanged."""
    if change.change_type == "deleted" or change.source_id not in checkpoint:
        return False
    return checkpoint[change.source_id] == (change.version or "")


def _counted_version(stored: str) -> str | None:
    """The version a checkpoint entry still stands for; None for a mark without one that is too old or undated."""
    if stored and not stored.startswith(_UNVERSIONED):
        return stored
    written = stored[len(_UNVERSIONED) :]
    return "" if written and time.time() - float(written) < UNVERSIONED_MARK_SECONDS else None


@contextmanager
def ts_only_noted() -> Iterator[Dict[str, str]]:
    """Inside the block, ``_store_ts`` writes nothing: it notes the times in the mapping the block receives."""
    noted: Dict[str, str] = {}
    token = _noted_ts.set(noted)
    try:
        yield noted
    finally:
        _noted_ts.reset(token)


class SyncMarks:
    """The part of ``AbstractConnector`` that reads and writes these notes."""

    config: ConnectorConfig
    logger: logging.Logger
    connector_type: str

    # Issue #12659: Redis key prefix used by _load_ts()/_store_ts(). Defaults to "connector:<connector_type>:ts:";
    # override when a connector's Redis namespace differs from its connector_type (e.g. GiteaConnector shares
    # GitLabConnector's "connector:gitlab:ts:" prefix).
    _ts_redis_prefix: str | None = None

    def _checkpoint_key(self) -> str:
        """A hash: source ID -> version. The set of IDs of earlier versions is ``...:checkpoint``, and expires."""
        return "connector:%s:checkpoint:versions" % self.config.connector_id

    async def _write_checkpoint(self, source_id: str, version: str | None = "") -> None:
        """Record that this version of *source_id* is processed."""
        try:
            from autobot_shared.redis_client import get_async_redis_client

            redis = await get_async_redis_client()
            if redis is None:
                return
            mark = version or "%s%d" % (_UNVERSIONED, time.time())
            await redis.hset(self._checkpoint_key(), source_id, mark)
            await redis.expire(self._checkpoint_key(), _CHECKPOINT_TTL_SECONDS)
        except Exception as exc:
            self.logger.warning("checkpoint write failed for %s: %s", source_id, exc)

    async def _read_checkpoint(self) -> Dict[str, str]:
        """The processed sources that still count, each with the version that was read (``""`` for none)."""
        try:
            from autobot_shared.redis_client import get_async_redis_client

            redis = await get_async_redis_client()
            if redis is None:
                return {}
            stored = await redis.hgetall(self._checkpoint_key())
            marks = {decode_redis_value(k): _counted_version(decode_redis_value(v)) for k, v in stored.items()}
            return {name: version for name, version in marks.items() if version is not None}
        except Exception as exc:
            self.logger.warning("checkpoint read failed: %s", exc)
            return {}

    async def _renew_checkpoint(self) -> None:
        """Give the checkpoint another lifetime: a listing gap may last for good (#24245)."""
        try:
            from autobot_shared.redis_client import get_async_redis_client

            redis = await get_async_redis_client()
            if redis is not None:
                await redis.expire(self._checkpoint_key(), _CHECKPOINT_TTL_SECONDS)
        except Exception as exc:
            self.logger.warning("checkpoint refresh failed: %s", exc)

    async def _forget_versionless(self) -> None:
        """After a run that ended with an error, take every source without a version out of the checkpoint (#24245).

        Nothing tells whether such a source changed, so its mark is good only for the run that resumes one that
        was cut off. It goes whether or not this run listed the source: with a listing that failed, or a gap in
        it, a source that is not in the list was not looked at, and a later run would skip it on the old mark.
        """
        source_ids = [name for name, version in (await self._read_checkpoint()).items() if not version]
        if not source_ids:
            return
        try:
            from autobot_shared.redis_client import get_async_redis_client

            redis = await get_async_redis_client()
            if redis is not None:
                await redis.hdel(self._checkpoint_key(), *source_ids)
        except Exception as exc:
            self.logger.warning("checkpoint entries were not removed: %s", exc)

    async def _clear_checkpoint(self) -> None:
        """Delete the Redis checkpoint for this connector."""
        try:
            from autobot_shared.redis_client import get_async_redis_client

            redis = await get_async_redis_client()
            if redis is None:
                return
            await redis.delete(self._checkpoint_key())
        except Exception as exc:
            self.logger.warning("checkpoint clear failed: %s", exc)

    def _ts_redis_key(self, source_id: str) -> str:
        prefix = self._ts_redis_prefix or ("connector:%s:ts:" % self.connector_type)
        return "%s%s:%s" % (prefix, self.config.connector_id, source_id)

    async def _load_ts(self, source_id: str) -> str | None:
        """Load the stored last-modified timestamp for *source_id* from Redis.

        A source that is looked up was seen, so its mark gets another lifetime, also when it did not change.

        Extracted from 6 byte-identical per-connector copies (Issue #12659):
        confluence, gitlab (+ gitea), jira, slack, gdrive, nextcloud.
        """
        try:
            from autobot_shared.redis_client import get_async_redis_client

            redis = await get_async_redis_client(database="knowledge")
            if redis is None:
                self.logger.warning("Redis client unavailable for load_ts")
                return None
            return decode_redis_value(await redis.getex(self._ts_redis_key(source_id), ex=_TS_REDIS_TTL_SECONDS))
        except Exception as exc:
            self.logger.warning("Redis load_ts failed for %s: %s", source_id, exc)
            return None

    async def _store_ts(self, source_id: str, ts: str) -> None:
        """Keep the last-modified time of *source_id*; inside :func:`ts_only_noted` it is only noted."""
        noted = _noted_ts.get()
        if noted is None:
            await self._write_ts(source_id, ts)
        else:
            noted[source_id] = ts

    async def _write_ts(self, source_id: str, ts: str) -> None:
        """Persist the last-modified timestamp for *source_id* in Redis."""
        try:
            from autobot_shared.redis_client import get_async_redis_client

            redis = await get_async_redis_client(database="knowledge")
            if redis is None:
                self.logger.warning("Redis client unavailable for store_ts")
                return
            await redis.set(self._ts_redis_key(source_id), ts, ex=_TS_REDIS_TTL_SECONDS)
        except Exception as exc:
            self.logger.warning("Redis store_ts failed for %s: %s", source_id, exc)
