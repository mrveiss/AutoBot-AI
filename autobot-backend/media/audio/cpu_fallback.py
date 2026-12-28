# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Speech recognition goes to the processor when the graphics card fails to load or run it (#20095).

The call that failed is retried once on the processor, and the card is tried again after a cool-down. Out of memory
moves only the model that ran out. A load or driver failure also keeps new loads off the card for the cool-down.
A model that fails its integrity check and a programming error are raised as they are. A loaded pipeline is moved
where it is, so two copies of it never exist.
"""

from __future__ import annotations

import gc
import re
import time
from typing import Any, Callable

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from llm_shared.torch_loader import lazy_torch

logger = get_logger(__name__)

#: How long the card is left alone after it failed, before it is tried again.
COOL_DOWN_SECONDS = env("AUTOBOT_WHISPER_GPU_COOL_DOWN_SECONDS")
#: What the graphics stack says when the card itself fails; a tensor left on the wrong device does not match.
_GPU_FAILURE = re.compile(
    r"cuda (out of memory|error|runtime error|driver)|cudnn|cublas|nvml|nvrtc|nvidia driver"
    r"|no cuda(-capable)? (gpus|device)",
    re.IGNORECASE,
)
#: On a pipeline that is off the card: ``(try again after, device, dtype)``.
_RETURN = "autobot_card_return"

_rest_until = 0.0
_discarders: list[Callable[[Any], None]] = []


def resting() -> bool:
    """True while new loads stay off the card after a load or driver failure."""
    return time.monotonic() < _rest_until


def load_kwargs(device_kwargs: Callable[[], dict]) -> dict:
    """``pipeline()`` arguments for a load made now: *device_kwargs*, or the processor while the card rests."""
    return {} if resting() else device_kwargs()


def on_unusable(discard: Callable[[Any], None]) -> None:
    """Register how a cache forgets a pipeline that could not be moved off the graphics card."""
    _discarders.append(discard)


def _out_of_memory(exc: BaseException) -> bool:
    if type(exc).__name__ == "OutOfMemoryError":  # torch's; Python's own is MemoryError
        return True
    return isinstance(exc, RuntimeError) and "cuda out of memory" in str(exc).lower()


def is_gpu_failure(exc: BaseException) -> bool:
    if type(exc).__name__ == "ModelIntegrityError":
        return False
    return _out_of_memory(exc) or (isinstance(exc, RuntimeError) and bool(_GPU_FAILURE.search(str(exc))))


def _rest() -> None:
    global _rest_until  # noqa: PLW0603
    _rest_until = time.monotonic() + COOL_DOWN_SECONDS


def _device(pipe: Any) -> str:
    return str(getattr(pipe, "device", "cpu"))


def _name(pipe: Any) -> str:
    return str(getattr(getattr(pipe, "model", None), "name_or_path", "speech model"))


def _come_back(pipe: Any, device: str, dtype: Any) -> None:
    setattr(pipe, _RETURN, (time.monotonic() + COOL_DOWN_SECONDS, device, dtype))


def _free_gpu_memory() -> None:
    gc.collect()
    try:
        lazy_torch().cuda.empty_cache()
    except Exception as exc:  # a broken driver must not stop the retry on the processor
        logger.warning("Could not release graphics memory: %s", type(exc).__name__)


def _move(pipe: Any, device: str, dtype: Any) -> None:
    """Move *pipe* itself, so everyone holding it sees the device it is on and no second copy is made."""
    pipe.model.to(device=device, dtype=dtype)
    pipe.device = lazy_torch().device(device)
    for name in ("torch_dtype", "dtype"):
        if name in vars(pipe):
            setattr(pipe, name, dtype)


def _to_cpu(pipe: Any) -> None:
    try:
        _move(pipe, "cpu", lazy_torch().float32)
    except Exception:
        _rest()  # a card that refuses the move rests
        for discard in _discarders:
            discard(pipe)  # the next call loads afresh
        raise
    _free_gpu_memory()


def _return_to_card(pipe: Any) -> None:
    """Move a pipeline that left the card back onto it, once its cool-down is over."""
    mark = getattr(pipe, "__dict__", {}).get(_RETURN)
    if not mark or resting() or time.monotonic() < mark[0]:
        return
    _after, device, dtype = mark
    try:
        _move(pipe, device, dtype)
    except Exception as exc:
        logger.warning("%s stays on the processor, the card refused it: %s", _name(pipe), type(exc).__name__)
        _to_cpu(pipe)
        _come_back(pipe, device, dtype)
        return
    delattr(pipe, _RETURN)
    logger.info("%s is back on %s", _name(pipe), device)


def build_with_fallback(build: Callable[[], Any]) -> Any:
    """*build*, which asks :func:`load_kwargs` for its device; once more on the processor if the card fails."""
    try:
        pipe = build()
    except Exception as exc:
        if resting() or not is_gpu_failure(exc):
            raise
        logger.error("The card failed to load a speech model (%s); loading on the processor", type(exc).__name__)
        _rest()
    else:
        if resting():  # loaded on the processor only because the card is resting
            _come_back(pipe, "cuda", lazy_torch().float16)
        return pipe
    _free_gpu_memory()  # outside the handler: the traceback held the half-built model
    pipe = build()
    _come_back(pipe, "cuda", lazy_torch().float16)
    return pipe


def retry_on_cpu(pipe: Any, call: Callable[[], Any], renew: Callable[[], None]) -> Any:
    """*call*, which runs *pipe*; once more on the processor if the card fails. The caller holds the engine."""
    _return_to_card(pipe)
    try:
        return call()
    except Exception as exc:
        device = _device(pipe)
        if not device.startswith("cuda") or not is_gpu_failure(exc):
            raise
        if not _out_of_memory(exc):
            _rest()
        logger.error("The card failed (%s); %s runs on the processor for now", type(exc).__name__, _name(pipe))
    dtype = getattr(pipe.model, "dtype", None) or lazy_torch().float16
    _to_cpu(pipe)
    _come_back(pipe, device, dtype)
    renew()  # the processor gets a whole budget of its own
    return call()
