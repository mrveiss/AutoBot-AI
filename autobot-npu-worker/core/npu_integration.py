# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""NPU worker integration — worker entry points (#12656).

The pool/client/queue implementation moved to ``autobot_shared.npu``. This file
and ``autobot-backend/npu_integration.py`` were forked copies of the same ~1000
lines; six of the seven shared symbols were byte-identical, and the seventh had
drifted in a way that hid a live defect (#12910 — this copy awaited a sync
``get_http_client``). One definition now, so a fix lands once.

``autobot_shared`` is a declared dependency of this worker (``-e ../autobot_shared``
in requirements.txt), so the import is expected to succeed here. Re-exported so
every existing ``from core.npu_integration import X`` keeps working; the lazy
singletons below stay worker-side, since they are this process's instances.
"""

from autobot_shared.logging_manager import get_logger
from autobot_shared.npu import USE_AUTHENTICATED_CLIENT  # noqa: F401
from autobot_shared.npu import NPUInferenceRequest  # noqa: F401
from autobot_shared.npu import WorkerState  # noqa: F401
from autobot_shared.npu import (  # noqa: F401
    NPUTaskQueue,
    NPUWorkerClient,
    NPUWorkerPool,
    get_service_url,
    load_worker_config,
)
from autobot_shared.npu import process_with_npu_queue_fallback as _shared_process_with_npu_fallback  # noqa: F401
from autobot_shared.singleton_factory import async_lazy_singleton
from autobot_shared.ssot_constants import CircuitState  # noqa: F401  (#12656: re-exported for callers)

logger = get_logger(__name__)


async def _init_npu_client() -> NPUWorkerClient:
    client = NPUWorkerClient()
    await client.check_health()  # never raises: an unreachable worker yields a client marked unavailable
    return client


async def _init_npu_pool() -> NPUWorkerPool:
    """The pool balances several NPU workers, with failover, health monitoring and circuit breakers (#168)."""
    pool = NPUWorkerPool()
    await pool.start_health_monitor()
    logger.info("NPU worker pool initialized (Issue #168)")
    return pool


async def _init_npu_queue() -> NPUTaskQueue:
    return NPUTaskQueue(await get_npu_client())


# One instance each; a caller gets it only after its setup finished (#24257).
get_npu_client = async_lazy_singleton(_init_npu_client)
get_npu_pool = async_lazy_singleton(_init_npu_pool)
get_npu_queue = async_lazy_singleton(_init_npu_queue)


async def process_with_npu_fallback(task_type, data, fallback_func):
    """Public signature unchanged; binds this process's queue singleton (#12656)."""
    return await _shared_process_with_npu_fallback(task_type, data, fallback_func, queue_getter=get_npu_queue)
