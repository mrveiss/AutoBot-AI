# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which NPU workers a request may go to, and in what order (#19706).

The worker registry (``NPUWorkerManager``) knows every paired worker and its health. Requests
used to go to one configured URL whatever the registry said, so a second worker got no traffic.

Moving a failed POST to the next worker can run the same job twice, for instance after a timeout
on a worker that is still computing. That costs compute only: embedding, transcription and
inference return their result and change nothing outside the worker's own cache and counters.
"""

import time
from itertools import count, takewhile
from typing import Any, Dict, Iterator, List, Tuple
from urllib.parse import urlparse

import aiohttp

from autobot_shared.egress_allowlist import normalize_origin, register_internal_origin_provider
from autobot_shared.env_utils import env_float_clamped
from autobot_shared.http_client import get_http_client
from autobot_shared.http_egress_guard import EGRESS_POLICY
from autobot_shared.logging_manager import get_logger
from autobot_shared.npu.worker_requests import taking

logger = get_logger(__name__)

_request_counter = count()


def _spread(workers: List[Any]) -> List[Any]:
    """Take turns among the workers tied for first place, so equal workers share the traffic."""
    if not workers:
        return workers

    def rank(worker: Any) -> tuple:
        return (worker.status.status, worker.config.priority, worker.status.current_load)

    tied = list(takewhile(lambda w: rank(w) == rank(workers[0]), workers))
    start = next(_request_counter) % len(tied)
    return tied[start:] + tied[:start] + workers[len(tied) :]


async def _paired_worker_origins() -> List[str]:
    """Registered workers are internal origins, or the egress guard would refuse all but the configured one.

    All of them, not only the healthy: a model load and a log level also go to a worker that is not (#24465).
    """
    from services import npu_worker_manager

    manager = npu_worker_manager.get_worker_manager.peek()
    return [] if manager is None else [w.config.url for w in await manager.list_workers()]


register_internal_origin_provider(_paired_worker_origins)


class _Unconfirmed(str):
    """The configured address, listed after the registry's workers: not known to be a worker of its own (#24454).

    It may be one of them under another spelling, so no attempt is shortened to leave it time.
    """


async def npu_worker_urls(configured_url: str) -> List[str]:
    """Healthy paired workers in dispatch order, then the configured URL.

    Only the registry this process already runs is read. Starting one here would start its
    health monitors in every process that embeds text, so such a process keeps using the
    configured URL. A registry failure must not stop a request the configured URL could serve.
    """
    from services import npu_worker_manager

    configured_url = configured_url.rstrip("/")
    manager = npu_worker_manager.get_worker_manager.peek()
    if manager is None:
        return [configured_url]
    try:
        workers = await manager.get_healthy_workers_sorted()
    except Exception as exc:
        logger.warning("NPU worker registry unreadable, using the configured URL: %s", exc)
        return [configured_url]
    urls = [w.config.url.rstrip("/") for w in _spread(workers)]
    return urls if configured_url in urls else [*urls, _Unconfirmed(configured_url)]


async def _post_inference(url: str, request_data: Dict[str, Any], timeout_seconds: float) -> Dict[str, Any]:
    """Run one inference on one worker."""
    http_client = get_http_client()
    async with await http_client.post(
        f"{url}/inference",
        json=request_data,
        timeout=attempt_timeout(timeout_seconds),
        guard_egress=EGRESS_POLICY,
    ) as response:
        if response.status != 200:
            raise RuntimeError(f"NPU Worker HTTP error: {response.status}")
        result_data = await response.json()
    if result_data.get("status") != "completed":
        raise RuntimeError(f"NPU processing failed: {result_data.get('error')}")
    return result_data.get("result", {})


#: Of the time left, what an attempt gets while another worker waits behind it; the last gets all that is left.
_ATTEMPT_SHARE = env_float_clamped("AUTOBOT_NPU_ATTEMPT_SHARE", 2 / 3, min_v=0.5, max_v=0.9)
#: How long a connection to a worker may take, so that a host that is gone does not cost a whole attempt.
_CONNECT_LIMIT_S = env_float_clamped("AUTOBOT_NPU_CONNECT_TIMEOUT_SECONDS", 5.0, min_v=0.5, positive_finite=True)


def _worker_identity(url: str) -> str:
    """One spelling for each base URL: scheme and host in lower case, the port explicit, no trailing slash."""
    origin = normalize_origin(url)
    return url if origin is None else origin + urlparse(url.strip()).path.rstrip("/")


def worker_attempts(urls: List[str], total_seconds: float) -> Iterator[Tuple[str, float]]:
    """Each worker with its time, all within *total_seconds* (#24454).

    A worker that hangs must leave time for the next, and a worker that is slow but working must not be cut off early:
    large embedding batches run one text after another. So an attempt is shortened only when another worker the
    registry found healthy waits behind it, and then gets most of what is left, not an equal part. Any other attempt,
    a single worker's too, gets all of it.
    """
    deadline = time.monotonic() + total_seconds
    for position, url in enumerate(urls, start=1):
        left = deadline - time.monotonic()
        if left <= 0:
            logger.warning("NPU request ran out of time before trying %s", url)
            return
        here = _worker_identity(url)
        backup = any(_worker_identity(o) != here and not isinstance(o, _Unconfirmed) for o in urls[position:])
        yield url, left * _ATTEMPT_SHARE if backup else left


def attempt_timeout(seconds: float) -> aiohttp.ClientTimeout:
    """The limits of one attempt: *seconds* in all, and a short one for the connection."""
    return aiohttp.ClientTimeout(total=seconds, sock_connect=min(seconds, _CONNECT_LIMIT_S))


async def post_inference_with_failover(
    configured_url: str, request_data: Dict[str, Any], timeout_seconds: float
) -> Dict[str, Any]:
    """Run an inference on the first worker that completes it; raise the last error if none does.

    A worker that said it does not take the task type is not sent it (#24440).
    """
    task_type = str(request_data.get("task_type"))
    urls = taking(await npu_worker_urls(configured_url), task_type)
    last_error: Exception = TimeoutError("NPU inference ran out of time")
    if not urls:
        last_error = RuntimeError(f"No NPU worker takes {task_type} tasks")
    for url, left in worker_attempts(urls, timeout_seconds):
        try:
            result = await _post_inference(url, request_data, left)
            if (
                request_data.get("task_type") in ("embedding_generation", "semantic_search")
                and result.get("mock") is not False
            ):
                raise RuntimeError("NPU worker returned made-up vectors or did not confirm their origin")
            return result
        except Exception as exc:
            logger.warning("NPU worker %s failed: %s", url, exc)
            last_error = exc
    raise last_error
