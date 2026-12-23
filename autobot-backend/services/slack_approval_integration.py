# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Slack Approval Integration with Redis Error Handling (#4163)

Provides Slack integration for approval workflow tracking with robust error handling
for Redis operations. Includes circuit breaker for persistent Redis failures.

Usage::

    from services.slack_approval_integration import SlackApprovalManager

    mgr = SlackApprovalManager()
    thread_id = await mgr.store_approval_thread(
        node_id="node-123",
        workflow_id="wf-abc",
        channel_id="C123456",
    )
    approval = await mgr.load_approval_thread(thread_id)
"""

import json
import time
from typing import Any, Dict

from autobot_shared.circuit_breaker import CircuitBreaker, CircuitBreakerConfig, CircuitBreakerOpenError
from autobot_shared.env_utils import env_float, env_int
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client

logger = get_logger(__name__)

# Redis database and key prefixes
_APPROVAL_REDIS_DB = "main"
_APPROVAL_THREAD_PREFIX = "approval_thread"
_CHANNEL_MAPPING_PREFIX = "slack_channel_mapping"
_APPROVAL_TTL_SECONDS = 86400  # 24 hours
_BREAKER_FAILURE_THRESHOLD = env_int("AUTOBOT_SLACK_APPROVAL_BREAKER_FAILURE_THRESHOLD", 3)
_BREAKER_RECOVERY_TIMEOUT_S = env_float("AUTOBOT_SLACK_APPROVAL_BREAKER_RECOVERY_TIMEOUT_S", 60.0)


def _new_breaker() -> CircuitBreaker:
    """The thread store's breaker: decaying failure count, one probe success closes, no slow-call opening."""
    return CircuitBreaker(
        "slack_approval_redis",
        CircuitBreakerConfig(
            failure_threshold=_BREAKER_FAILURE_THRESHOLD,
            recovery_timeout=_BREAKER_RECOVERY_TIMEOUT_S,
            success_threshold=1,
            timeout=None,
            reset_on_success=False,
            slow_call_threshold=float("inf"),
        ),
    )


class SlackApprovalManager:
    """
    Manages Slack approval thread tracking with Redis backend and circuit breaker.

    Every Redis operation runs through the shared ``CircuitBreaker`` (#18554) and degrades
    gracefully (None/False) when Redis is unavailable or the breaker is open.
    """

    def __init__(self) -> None:
        """Initialize the Slack approval manager with its shared-breaker instance."""
        self._breaker = _new_breaker()

    async def _redis_call(self, operation: str, func, *args):
        """Run ``func(client, *args)`` through the breaker; a missing client counts as a failure."""

        async def _guarded():
            client = await get_async_redis_client(database=_APPROVAL_REDIS_DB)
            if client is None:
                raise ConnectionError(f"Redis client is None ({operation})")
            return await func(client, *args)

        return await self._breaker.call_async(_guarded)

    async def store_approval_thread(
        self,
        node_id: str,
        workflow_id: str,
        channel_id: str,
        thread_ts: str | None = None,
        approval_context: Dict[str, Any] | None = None,
    ) -> str | None:
        """
        Store approval thread metadata in Redis.

        Args:
            node_id: Node executing the approval workflow
            workflow_id: Workflow requesting approval
            channel_id: Slack channel for the approval thread
            thread_ts: Slack thread timestamp (if replying to existing thread)
            approval_context: Additional context dict (approval_type, required_approvers, etc.)

        Returns:
            Thread ID on success, None if Redis is unavailable or circuit is open.
            Logs warnings/errors but does not raise.
        """
        thread_id = f"{node_id}:{workflow_id}:{int(time.time())}"
        record: Dict[str, Any] = {
            "thread_id": thread_id,
            "node_id": node_id,
            "workflow_id": workflow_id,
            "channel_id": channel_id,
            "thread_ts": thread_ts,
            "created_at": time.time(),
            "context": approval_context or {},
        }

        async def _store(client) -> None:
            key = f"{_APPROVAL_THREAD_PREFIX}:{thread_id}"
            await client.set(key, json.dumps(record), ex=_APPROVAL_TTL_SECONDS)

        try:
            await self._redis_call("store_approval_thread", _store)
        except CircuitBreakerOpenError:
            self._log_skipped("store_approval_thread")
            return None
        except Exception as exc:
            logger.error("Failed to store approval thread for node=%s workflow=%s: %s", node_id, workflow_id, exc)
            return None
        logger.info(
            "Stored approval thread %s (node=%s, workflow=%s, channel=%s)",
            thread_id,
            node_id,
            workflow_id,
            channel_id,
        )
        return thread_id

    async def load_approval_thread(self, thread_id: str) -> Dict[str, Any] | None:
        """
        Load approval thread metadata from Redis.

        Args:
            thread_id: Thread ID to retrieve

        Returns:
            Approval thread dict on success, None if not found or Redis unavailable.
            Logs warnings/errors but does not raise.
        """

        async def _load(client) -> Dict[str, Any] | None:
            raw = await client.get(f"{_APPROVAL_THREAD_PREFIX}:{thread_id}")
            return None if raw is None else json.loads(raw)

        try:
            record = await self._redis_call("load_approval_thread", _load)
        except CircuitBreakerOpenError:
            self._log_skipped("load_approval_thread")
            return None
        except json.JSONDecodeError as exc:
            logger.error("Malformed JSON in approval thread %s: %s", thread_id, exc)
            return None
        except Exception as exc:
            logger.error("Failed to load approval thread %s: %s", thread_id, exc)
            return None
        if record is None:
            logger.warning("Approval thread %s not found in Redis", thread_id)
            return None
        logger.debug("Loaded approval thread %s", thread_id)
        return record

    async def manage_channel_mapping(
        self,
        workspace_id: str,
        workflow_name: str,
        channel_id: str,
        operation: str = "set",
    ) -> bool:
        """
        Store or retrieve Slack channel mapping for workflow approvals.

        Tracks which Slack channel approvals for a given workflow should be posted to.
        Used to ensure all approvals for a workflow go to the same channel.

        Args:
            workspace_id: Slack workspace ID
            workflow_name: Workflow name/identifier
            channel_id: Slack channel ID
            operation: "set" to store mapping, "get" to retrieve

        Returns:
            True if successful, False if Redis unavailable.
            Logs warnings/errors but does not raise.
        """
        if operation not in ("set", "get"):
            logger.warning("Unknown manage_channel_mapping operation: %s", operation)
            return False
        mapping_key = f"{_CHANNEL_MAPPING_PREFIX}:{workspace_id}:{workflow_name}"

        async def _map(client) -> bool:
            if operation == "set":
                data = json.dumps({"channel_id": channel_id, "mapped_at": time.time()})
                await client.set(mapping_key, data, ex=_APPROVAL_TTL_SECONDS)
                return True
            raw = await client.get(mapping_key)
            if raw is None:
                return False
            json.loads(raw)
            return True

        try:
            found = await self._redis_call("manage_channel_mapping", _map)
        except CircuitBreakerOpenError:
            self._log_skipped("manage_channel_mapping")
            return False
        except json.JSONDecodeError as exc:
            logger.error("Malformed JSON in channel mapping for %s:%s: %s", workspace_id, workflow_name, exc)
            return False
        except Exception as exc:
            logger.error("Failed to manage channel mapping for %s:%s: %s", workspace_id, workflow_name, exc)
            return False
        logger.debug(
            "Channel mapping %s for workflow %s in workspace %s: %s", operation, workflow_name, workspace_id, found
        )
        return found

    def _log_skipped(self, operation: str) -> None:
        """Log that a Redis operation was skipped because the breaker is open."""
        logger.warning(
            "Skipping Redis %s (circuit=%s, failures=%d)",
            operation,
            self._breaker.state,
            self._breaker.failure_count,
        )
