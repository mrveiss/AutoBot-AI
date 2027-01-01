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
import threading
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
#: On a pipeline: how to build it again; and, once it was given up, what took its place.
_REBUILD, _REPLACED = "autobot_rebuild", "autobot_replaced_by"

_rest_until = 0.0
_releasing = threading.Lock()
_replacers: list[Callable[[Any, Any], None]] = []


def resting() -> bool:
    """True while new loads stay off the card after a load or driver failure."""
    return time.monotonic() < _rest_until


def load_kwargs(device_kwargs: Callable[[], dict], on_cpu: bool | None = None) -> dict:
    """``pipeline()`` arguments for a load made now: *device_kwargs*, or the processor while the card rests.

    *on_cpu*: what :func:`build_with_fallback` decided for this attempt; None asks whether the card rests now.

    The processor is always named: left without a device, the model library may choose the card by itself.
    """
    off_card = resting() if on_cpu is None else on_cpu
    return (None if off_card else device_kwargs()) or {"device": "cpu"}


def on_unusable(replace: Callable[[Any, Any], None]) -> None:
    """Register how a cache swaps a pipeline that could not be moved off the card for a fresh one, or None."""
    _replacers.append(replace)


def load_again(model_id: str, build: Callable[[str, str], Any]) -> Any:
    """A fresh pipeline for *model_id*, built by *build* and verified as every load is."""
    from autobot_shared.pinned_model_registry import load_verified

    (pipe,) = load_verified(model_id, lambda revision: build(model_id, revision))
    return pipe


def is_out_of_memory(exc: BaseException) -> bool:
    if type(exc).__name__ == "OutOfMemoryError":  # torch's; Python's own is MemoryError
        return True
    return isinstance(exc, RuntimeError) and "cuda out of memory" in str(exc).lower()


def is_gpu_failure(exc: BaseException) -> bool:
    if type(exc).__name__ == "ModelIntegrityError":
        return False
    return is_out_of_memory(exc) or (isinstance(exc, RuntimeError) and bool(_GPU_FAILURE.search(str(exc))))


def _rest() -> None:
    global _rest_until  # noqa: PLW0603
    _rest_until = time.monotonic() + COOL_DOWN_SECONDS


def card_failed(exc: BaseException) -> bool:
    """True when *exc* is a failure of the card itself, which then rests; for a question asked before a load."""
    if not is_gpu_failure(exc):
        return False
    logger.error("The card does not answer (%s); speech models load on the processor for now", type(exc).__name__)
    _rest()
    return True


def _device(pipe: Any) -> str:
    return str(getattr(pipe, "device", "cpu"))


def _name(pipe: Any) -> str:
    return str(getattr(getattr(pipe, "model", None), "name_or_path", "speech model"))


def _come_back(pipe: Any, device: str, dtype: Any) -> None:
    setattr(pipe, _RETURN, (time.monotonic() + COOL_DOWN_SECONDS, device, dtype))


def release_cached_memory() -> None:
    """Give memory torch keeps for later back to the card. BLOCKING; never raises, and never waits for another call."""
    if not _releasing.acquire(blocking=False):  # one stuck in the driver must not hold up a thread per clip
        return
    try:
        lazy_torch().cuda.empty_cache()
    except Exception as exc:  # a broken driver must not stop the retry on the processor
        logger.warning("Could not release graphics memory: %s", type(exc).__name__)
    finally:
        _releasing.release()


def free_gpu_memory() -> None:
    gc.collect()
    release_cached_memory()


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
        raise
    free_gpu_memory()


def _replace(pipe: Any, failure: Exception) -> Any:
    """A fresh pipeline on the processor for one that could not be moved there, built once; else *failure*."""
    rebuild, fresh = getattr(pipe, "__dict__", {}).get(_REBUILD), None
    logger.error("%s could not be moved to the processor (%s)", _name(pipe), type(failure).__name__)
    try:
        fresh = rebuild() if rebuild else None  # stays off the card, also when the rest is over by now
    finally:
        for replace in _replacers:
            replace(pipe, fresh)  # no cache keeps the unusable one
    if fresh is None:
        raise failure
    setattr(pipe, _REPLACED, fresh)
    return fresh


def _current(pipe: Any) -> Any:
    """*pipe*, or what took its place: a caller may hold one for a whole recording."""
    while (fresh := getattr(pipe, "__dict__", {}).get(_REPLACED)) is not None:
        pipe = fresh
    return pipe


def _return_to_card(pipe: Any) -> Any:
    """Move a pipeline that left the card back onto it, once its cool-down is over; the pipeline to use."""
    mark = getattr(pipe, "__dict__", {}).get(_RETURN)
    if not mark or resting() or time.monotonic() < mark[0]:
        return pipe
    _after, device, dtype = mark
    try:
        _move(pipe, device, dtype)
    except Exception as exc:
        logger.warning("%s stays on the processor, the card refused it: %s", _name(pipe), type(exc).__name__)
        try:
            _to_cpu(pipe)
        except Exception as stuck:
            return _replace(pipe, stuck)
        _come_back(pipe, device, dtype)
        return pipe
    delattr(pipe, _RETURN)
    logger.info("%s is back on %s", _name(pipe), device)
    return pipe


def build_with_fallback(
    build: Callable[[bool], Any], rebuild: Callable[[], Any] | None = None, on_cpu: bool = False
) -> Any:
    """*build*, told whether to stay off the card; once more on the processor if the card fails.

    The device is decided once per attempt, so a rest that starts or ends during a load changes nothing for it.

    *rebuild*: how to load the same pipeline again, should it later fail to move off the card.
    *on_cpu*: stay off the card even if it is not resting.
    """
    on_cpu = on_cpu or resting()
    try:
        pipe = build(on_cpu)
    except Exception as exc:
        if on_cpu or not is_gpu_failure(exc):
            raise
        logger.error("The card failed to load a speech model (%s); loading on the processor", type(exc).__name__)
        _rest()
    else:
        if on_cpu:  # on the processor only because the card is resting
            _come_back(pipe, "cuda", lazy_torch().float16)
        setattr(pipe, _REBUILD, rebuild)
        return pipe
    free_gpu_memory()  # outside the handler: the traceback held the half-built model
    pipe = build(True)
    _come_back(pipe, "cuda", lazy_torch().float16)
    setattr(pipe, _REBUILD, rebuild)
    return pipe


def retry_on_cpu(pipe: Any, call: Callable[[Any], Any], renew: Callable[[bool], None]) -> Any:
    """*call* with *pipe*; once more on the processor if the card fails. The caller holds the engine.

    *renew* starts a new time budget: with True for moving or rebuilding the model, with False for the inference.
    """
    renew(True)
    pipe = _return_to_card(_current(pipe))
    renew(False)
    try:
        return call(pipe)
    except Exception as exc:
        device = _device(pipe)
        if not device.startswith("cuda") or not is_gpu_failure(exc):
            raise
        if not is_out_of_memory(exc):
            _rest()
        logger.error("The card failed (%s); %s runs on the processor for now", type(exc).__name__, _name(pipe))
    renew(True)
    dtype = getattr(pipe.model, "dtype", None) or lazy_torch().float16
    try:
        _to_cpu(pipe)
    except Exception as stuck:
        pipe = _replace(pipe, stuck)
    else:
        _come_back(pipe, device, dtype)
    renew(False)  # the processor gets a whole budget of its own
    return call(pipe)
