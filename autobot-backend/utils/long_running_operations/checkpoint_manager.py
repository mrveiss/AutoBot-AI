# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Checkpoint Manager for Long-Running Operations

Issue #381: Extracted from long_running_operations_framework.py god class refactoring.
Handles checkpoint save/load/resume functionality.

Issue #14187: the Redis-cached copy of a checkpoint used to be pickle.dumps()'d
alongside the JSON file that is the primary, on-disk copy of the same dict --
so the Redis cache is now JSON too, removing the pickle.loads() sink outright
rather than narrowing it. Trust boundary: whoever can write the
``checkpoint:{operation_id}:{checkpoint_id}`` Redis hash key, which is this
process (and any other principal that can reach this Redis instance -- a wider
set than "our own file on our own disk", per #14124). A key written by the
pre-#14187 code is not migrated in place: entries older than TTL_7_DAYS expire
on their own, and any not-yet-expired legacy entry fails json.loads() (it is
not valid JSON), is dropped from the cache, and is served from the JSON file
store instead -- which is written first, on every save, and is therefore
never behind the cache. See load_checkpoint()/_list_checkpoints_from_redis().
"""

import json
from datetime import datetime, timezone
from typing import Any, Dict, List

import aiofiles
import redis.asyncio as redis

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_scan import delete_keys, scan_keys
from autobot_shared.runtime_data_paths import runtime_data_dir
from autobot_shared.time_utils import parse_utc_iso
from constants.path_constants import PATH
from constants.ttl_constants import TTL_7_DAYS

from .types import OperationCheckpoint

logger = get_logger(__name__)


class OperationCheckpointManager:
    """Manages operation checkpoints for pause/resume capability."""

    def __init__(self, redis_client: redis.Redis | None = None):
        """Initialize checkpoint manager with optional Redis client."""
        self.redis_client = redis_client
        self.checkpoint_dir = runtime_data_dir(PATH.PROJECT_ROOT / "data") / "operation_checkpoints"
        self.checkpoint_dir.mkdir(parents=True, exist_ok=True)

    def _create_checkpoint_data(self, checkpoint: OperationCheckpoint) -> Dict[str, Any]:
        """
        Create serializable checkpoint data dictionary.

        Issue #620.

        Args:
            checkpoint: The checkpoint object to serialize

        Returns:
            Dictionary representation of the checkpoint
        """
        return {
            "checkpoint_id": checkpoint.checkpoint_id,
            "operation_id": checkpoint.operation_id,
            "checkpoint_time": checkpoint.checkpoint_time.isoformat(),
            "progress_percent": checkpoint.progress_percent,
            "state_data": checkpoint.state_data,
            "metadata": checkpoint.metadata,
        }

    async def _save_checkpoint_to_file(self, checkpoint_id: str, checkpoint_data: Dict[str, Any]) -> None:
        """
        Save checkpoint data to file storage.

        Issue #620.

        Args:
            checkpoint_id: The checkpoint ID for filename
            checkpoint_data: The data to save
        """
        checkpoint_file = self.checkpoint_dir / f"{checkpoint_id}.json"
        async with aiofiles.open(checkpoint_file, "w", encoding="utf-8") as f:
            await f.write(json.dumps(checkpoint_data, indent=2))

    async def _save_checkpoint_to_redis(
        self,
        operation_id: str,
        checkpoint_id: str,
        checkpoint_data: Dict[str, Any],
        checkpoint_time: datetime,
        progress_percent: float,
    ) -> None:
        """
        Save checkpoint data to Redis for fast lookup.

        Issue #620.

        Args:
            operation_id: The operation ID
            checkpoint_id: The checkpoint ID
            checkpoint_data: The data to save
            checkpoint_time: The checkpoint timestamp
            progress_percent: The progress percentage
        """
        if not self.redis_client:
            return

        try:
            redis_key = f"checkpoint:{operation_id}:{checkpoint_id}"
            await self.redis_client.hset(
                redis_key,
                mapping={
                    "data": json.dumps(checkpoint_data),
                    "progress": str(progress_percent),
                    "timestamp": checkpoint_time.isoformat(),
                },
            )
            await self.redis_client.expire(redis_key, TTL_7_DAYS)
        except Exception as e:
            logger.warning("Failed to save checkpoint to Redis: %s", e)

    async def save_checkpoint(
        self,
        operation_id: str,
        checkpoint_id: str,
        progress_percent: float,
        state_data: Dict[str, Any],
        metadata: Dict[str, Any] | None = None,
    ) -> OperationCheckpoint:
        """
        Save a checkpoint for an operation.

        Args:
            operation_id: The operation ID
            checkpoint_id: Unique checkpoint identifier
            progress_percent: Current progress percentage
            state_data: Serializable state data for resume
            metadata: Optional metadata about the checkpoint

        Returns:
            The created checkpoint
        """
        checkpoint = OperationCheckpoint(
            checkpoint_id=checkpoint_id,
            operation_id=operation_id,
            checkpoint_time=datetime.now(tz=timezone.utc),
            progress_percent=progress_percent,
            state_data=state_data,
            metadata=metadata or {},
        )

        # Create serializable checkpoint data
        checkpoint_data = self._create_checkpoint_data(checkpoint)

        # Save to file (primary storage)
        await self._save_checkpoint_to_file(checkpoint_id, checkpoint_data)

        # Also save to Redis for fast lookup if available
        await self._save_checkpoint_to_redis(
            operation_id,
            checkpoint_id,
            checkpoint_data,
            checkpoint.checkpoint_time,
            progress_percent,
        )

        logger.info(
            "Checkpoint saved: %s at %.1f%%",
            checkpoint_id,
            progress_percent,
        )

        return checkpoint

    async def load_checkpoint(self, checkpoint_id: str) -> OperationCheckpoint | None:
        """
        Load a checkpoint by ID.

        Args:
            checkpoint_id: The checkpoint ID to load

        Returns:
            The checkpoint or None if not found
        """
        # Try Redis first for speed
        if self.redis_client:
            try:
                # Find the operation ID first
                keys = await scan_keys(self.redis_client, f"checkpoint:*:{checkpoint_id}")
                if keys:
                    redis_key = keys[0]
                    data = await self.redis_client.hget(redis_key, "data")
                    if data:
                        try:
                            checkpoint_data = json.loads(data)
                        except (json.JSONDecodeError, UnicodeDecodeError):
                            # Issue #14187: a pre-migration entry cached the
                            # payload with pickle. Never deserialize it --
                            # drop the stale key and fall through to the file
                            # store below, which holds the same checkpoint.
                            logger.info(
                                "Discarding pre-#14187 checkpoint cache entry %s (recovered from file store)",
                                redis_key,
                            )
                            await self.redis_client.delete(redis_key)
                        else:
                            return self._parse_checkpoint_data(checkpoint_data)
            except Exception as e:
                logger.warning("Failed to load checkpoint from Redis: %s", e)

        # Fall back to file storage
        checkpoint_file = self.checkpoint_dir / f"{checkpoint_id}.json"
        if checkpoint_file.exists():
            async with aiofiles.open(checkpoint_file, "r", encoding="utf-8") as f:
                checkpoint_data = json.loads(await f.read())
                return self._parse_checkpoint_data(checkpoint_data)

        return None

    def _parse_checkpoint_data(self, checkpoint_data: Dict[str, Any]) -> OperationCheckpoint:
        """
        Parse checkpoint data dict into OperationCheckpoint object.

        Issue #620: Extracted from list_checkpoints to reduce duplication.

        Args:
            checkpoint_data: Dictionary containing checkpoint data

        Returns:
            OperationCheckpoint object
        """
        checkpoint_id = checkpoint_data["checkpoint_id"]
        if not isinstance(checkpoint_id, str):  # the listing keys a set by it, so a list would end the whole listing
            raise TypeError(f"checkpoint_id is a {type(checkpoint_id).__name__}, not text")
        return OperationCheckpoint(
            checkpoint_id=checkpoint_id,
            operation_id=checkpoint_data["operation_id"],
            checkpoint_time=parse_utc_iso(checkpoint_data["checkpoint_time"]),
            progress_percent=checkpoint_data["progress_percent"],
            state_data=checkpoint_data["state_data"],
            metadata=checkpoint_data.get("metadata", {}),
        )

    async def _list_checkpoints_from_redis(self, operation_id: str) -> List[OperationCheckpoint]:
        """
        List checkpoints from Redis storage.

        Issue #620: Extracted from list_checkpoints to reduce function length.

        Args:
            operation_id: The operation ID

        Returns:
            List of checkpoints from Redis
        """
        checkpoints = []
        if not self.redis_client:
            return checkpoints

        # Issue #397: Fix N+1 query pattern - use pipeline for batch retrieval
        try:
            keys = await scan_keys(self.redis_client, f"checkpoint:{operation_id}:*")
            if not keys:
                return checkpoints
            pipe = self.redis_client.pipeline()
            for key in keys:
                pipe.hget(key, "data")
            results = await pipe.execute(raise_on_error=False)  # a key that is no hash answers with its error
        except Exception as e:
            logger.warning("Failed to list checkpoints from Redis: %s", e)
            return checkpoints

        # Issue #14187: one pre-migration (pickle) entry -- or any other
        # single malformed or mistyped entry -- no longer aborts the whole batch (the
        # original loop lived entirely inside one try/except, so the first
        # bad entry lost every later one it hadn't reached yet). Each entry
        # is now handled individually and always recovered via the
        # file-store merge in list_checkpoints() regardless of how it fails.
        for key, data in zip(keys, results):
            if not data:
                continue
            try:
                checkpoint_data = json.loads(data)
            except (json.JSONDecodeError, UnicodeDecodeError):
                logger.info(
                    "Discarding pre-#14187 checkpoint cache entry %s (recovered from file store)",
                    key,
                )
                try:
                    await self.redis_client.delete(key)
                except Exception as e:
                    logger.warning("Failed to delete stale checkpoint cache entry %s: %s", key, e)
                continue
            except TypeError:  # #14438: Redis's error for that key; no legacy entry, so a person can look at it
                logger.warning("Checkpoint cache entry %s could not be read (%s); skipped", key, type(data).__name__)
                continue
            try:
                checkpoints.append(self._parse_checkpoint_data(checkpoint_data))
            except Exception as e:
                logger.warning("Failed to parse cached checkpoint %s: %s", key, e)

        return checkpoints

    async def _list_checkpoints_from_files(
        self,
        operation_id: str,
        existing_ids: set,
    ) -> List[OperationCheckpoint]:
        """
        List checkpoints from file storage, avoiding duplicates.

        Issue #620: Extracted from list_checkpoints to reduce function length.

        Args:
            operation_id: The operation ID
            existing_ids: Set of checkpoint IDs already found (to avoid duplicates)

        Returns:
            List of checkpoints from file storage
        """
        checkpoints = []

        for checkpoint_file in self.checkpoint_dir.glob("*.json"):
            try:
                async with aiofiles.open(checkpoint_file, "r", encoding="utf-8") as f:
                    checkpoint_data = json.loads(await f.read())
                    if checkpoint_data.get("operation_id") == operation_id:
                        checkpoint_id = checkpoint_data["checkpoint_id"]
                        if checkpoint_id not in existing_ids:
                            checkpoints.append(self._parse_checkpoint_data(checkpoint_data))
            except Exception as e:
                logger.warning("Failed to read checkpoint file %s: %s", checkpoint_file, e)

        return checkpoints

    async def list_checkpoints(self, operation_id: str) -> List[OperationCheckpoint]:
        """
        List all checkpoints for an operation.

        Issue #620: Refactored to use helper methods.

        Args:
            operation_id: The operation ID

        Returns:
            List of checkpoints sorted by time
        """
        # Get checkpoints from Redis
        checkpoints = await self._list_checkpoints_from_redis(operation_id)

        # Get checkpoints from file storage (avoiding duplicates)
        existing_ids = {c.checkpoint_id for c in checkpoints}
        file_checkpoints = await self._list_checkpoints_from_files(operation_id, existing_ids)
        checkpoints.extend(file_checkpoints)

        # Sort by checkpoint time
        checkpoints.sort(key=lambda x: x.checkpoint_time)
        return checkpoints

    async def delete_checkpoint(self, checkpoint_id: str) -> bool:
        """
        Delete a checkpoint.

        Args:
            checkpoint_id: The checkpoint ID to delete

        Returns:
            True if deleted, False otherwise
        """
        deleted = False

        # Delete from Redis
        if self.redis_client:
            try:
                keys = await scan_keys(self.redis_client, f"checkpoint:*:{checkpoint_id}")
                # Issue #397: Fix N+1 pattern - batch delete using unpack
                if keys:
                    await delete_keys(self.redis_client, keys)
                    deleted = True
            except Exception as e:
                logger.warning("Failed to delete checkpoint from Redis: %s", e)

        # Delete from file storage
        checkpoint_file = self.checkpoint_dir / f"{checkpoint_id}.json"
        if checkpoint_file.exists():
            checkpoint_file.unlink()
            deleted = True

        return deleted

    async def get_latest_checkpoint(self, operation_id: str) -> OperationCheckpoint | None:
        """
        Get the most recent checkpoint for an operation.

        Args:
            operation_id: The operation ID

        Returns:
            The latest checkpoint or None
        """
        checkpoints = await self.list_checkpoints(operation_id)
        return checkpoints[-1] if checkpoints else None
