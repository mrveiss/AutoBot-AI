# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Speech recognition goes to the processor once the graphics card fails to load or run it (#20095).

One retry, for out of memory and driver errors only: a model that fails its integrity check and a programming error
are raised as they are. A loaded pipeline is moved where it is, so two copies never exist. After the first failure
the process stays on the processor until it is restarted.
"""

from __future__ import annotations

import gc
import re
from typing import Any, Callable

from autobot_shared.logging_manager import get_logger
from llm_shared.torch_loader import lazy_torch

logger = get_logger(__name__)

#: What the graphics stack says when the card itself fails; a tensor left on the wrong device does not match.
_GPU_FAILURE = re.compile(
    r"cuda (out of memory|error|runtime error|driver)|cudnn|cublas|nvml|nvrtc|nvidia driver"
    r"|no cuda(-capable)? (gpus|device)",
    re.IGNORECASE,
)

_forced = False
_discarders: list[Callable[[Any], None]] = []


def forced() -> bool:
    """True once the graphics card has failed: every later load uses the processor."""
    return _forced


def on_unusable(discard: Callable[[Any], None]) -> None:
    """Register how a cache forgets a pipeline that could not be moved off the graphics card."""
    _discarders.append(discard)


def is_gpu_failure(exc: BaseException) -> bool:
    if type(exc).__name__ == "OutOfMemoryError":  # torch's; Python's own is MemoryError
        return True
    return (
        type(exc).__name__ != "ModelIntegrityError"
        and isinstance(exc, RuntimeError)
        and bool(_GPU_FAILURE.search(str(exc)))
    )


def _force_cpu(exc: BaseException) -> None:
    global _forced  # noqa: PLW0603
    _forced = True
    logger.error(
        "The graphics card failed (%s); speech recognition uses the processor until restart", type(exc).__name__
    )


def _free_gpu_memory() -> None:
    gc.collect()
    try:
        lazy_torch().cuda.empty_cache()
    except Exception as exc:  # a broken driver must not stop the retry on the processor
        logger.warning("Could not release graphics memory: %s", type(exc).__name__)


def build_with_fallback(build: Callable[[], Any]) -> Any:
    """*build*, which reads :func:`forced` to choose its device; once more on the processor if the card fails."""
    try:
        return build()
    except Exception as exc:
        if _forced or not is_gpu_failure(exc):
            raise
        _force_cpu(exc)
    _free_gpu_memory()  # outside the handler: the traceback held the half-built model
    return build()


def _move_to_cpu(pipe: Any) -> None:
    """Move *pipe* itself, so everyone holding it sees the processor and no second copy is made."""
    torch = lazy_torch()
    try:
        pipe.model.to(device="cpu", dtype=torch.float32)
        pipe.device = torch.device("cpu")
        for name in ("torch_dtype", "dtype"):
            if name in vars(pipe):
                setattr(pipe, name, torch.float32)
    except Exception:
        for discard in _discarders:
            discard(pipe)  # the next call loads afresh, on the processor
        raise
    _free_gpu_memory()


def retry_on_cpu(pipe: Any, call: Callable[[], Any], renew: Callable[[], None]) -> Any:
    """*call*, which runs *pipe*; once more on the processor if the card fails. The caller holds the engine."""
    try:
        return call()
    except Exception as exc:
        if not str(getattr(pipe, "device", "cpu")).startswith("cuda") or not is_gpu_failure(exc):
            raise
        _force_cpu(exc)
    _move_to_cpu(pipe)
    renew()  # the processor gets a whole budget of its own
    return call()
