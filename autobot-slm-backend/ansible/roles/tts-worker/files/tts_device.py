# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where the speech model runs (#13766): the NVIDIA card when it is usable and has room, else the processor.

Deployed beside ``tts-worker.py``. torch is imported where it is used, so this file loads without it. The
language model and speech recognition share the card, so free memory is asked for before the model moves there.
"""

import getpass
import logging
import os
import tempfile
import threading
import time
import traceback
from contextlib import closing
from pathlib import Path
from typing import Callable, Iterator, Optional, TypeVar

logger = logging.getLogger("tts-worker")
T = TypeVar("T")

CPU = "cpu"
CARD = "cuda"
#: torch's own classes for a failure of the card, and what the text of one holds when the class is a RuntimeError.
_CARD_FAILURE_TYPES = ("OutOfMemoryError", "AcceleratorError")
_CARD_FAILURE_WORDS = (
    "cuda out of memory",
    "cuda error",
    "cudaerror",
    "cuda kernel",
    "cuda runtime",
    "cudnn",
    "cublas",
    "no cuda gpus",
)
#: torch's texts for a model and an input on different devices: a fault of the program, not of the card.
_DEVICE_MISMATCH_WORDS = ("same device", "two devices", "should be the same")


def _torch():
    import torch

    return torch


def check_cache_writable(models_dir: Path) -> None:
    """Validate that the TTS model cache directory and its HF subdirs are writable.

    pocket_tts catches PermissionError and re-raises with a misleading
    'accept terms / hf auth login' message. This check surfaces the real
    cause early so the operator sees the correct fix (#3466, #3471).
    """
    try:
        models_dir.mkdir(parents=True, exist_ok=True)
    except PermissionError:
        pass  # fall through to the access check below

    # The root dir plus the HuggingFace Hub cache subdirs where pocket_tts reads and writes model shards (#3471).
    subdirs = [models_dir / name for name in ("hub", "xet")]
    for check_path in [models_dir, *(subdir for subdir in subdirs if subdir.exists())]:
        if not os.access(check_path, os.W_OK):
            logger.error(
                "TTS model cache directory %s is not writable by %s. "
                "Run: sudo chown -R autobot-tts:autobot-tts %s  "
                "Or re-run setup provisioning to fix automatically. (#3466)",
                check_path,
                getpass.getuser(),
                models_dir,
            )
            raise SystemExit(1)


def with_temp_file(data: bytes, suffix: str, use: Callable[[str], T]) -> T:
    """``use(path)`` of a temporary file holding *data*; blocking, so run off the event loop.

    Made, used and removed in the one thread, so a cancelled request leaves no file behind, nor does a failed write.
    """
    handle, path = tempfile.mkstemp(suffix=suffix)
    try:
        with os.fdopen(handle, "wb") as tmp:
            tmp.write(data)
        return use(path)
    finally:
        os.unlink(path)


def card_refusal(min_free_mb: int) -> Optional[str]:
    """Why the card is not used; ``None`` when it may be. Asked at start and at every retry."""
    if os.getenv("TTS_FORCE_CPU", "").strip().lower() == "true":  # set by the unit on a node that must not use it
        return "the card is switched off (TTS_FORCE_CPU)"
    try:
        torch = _torch()
        if not torch.cuda.is_available():
            return "no NVIDIA card this torch build can use"
        free_mb = torch.cuda.mem_get_info()[0] // 2**20
    except Exception as exc:
        return f"the card could not be asked ({type(exc).__name__})"
    if free_mb < min_free_mb:
        return f"{free_mb} MiB free on the card, {min_free_mb} MiB needed"
    return None


def load_on_best_device(load: Callable, min_free_mb: int) -> tuple:
    """``(model, device, why_not_the_card)``; *load* returns a model on the processor."""
    model = load()
    why = card_refusal(min_free_mb)
    if why is None:
        try:
            model.to(CARD)
            return model, CARD, None
        except Exception as exc:
            why = f"the model could not be moved to the card ({type(exc).__name__})"
        model = None  # a move that failed part way leaves it unusable; dropped before its memory is given back
        release_card()
        model = load()
    return model, CPU, why


def is_device_mismatch(error: BaseException) -> bool:
    """True when the model and its input were on different devices: the program's fault, not the card's."""
    text = str(error).lower()
    return isinstance(error, RuntimeError) and "cuda" in text and any(word in text for word in _DEVICE_MISMATCH_WORDS)


def is_card_failure(error: BaseException) -> bool:
    """True for a failure of the card itself, out of memory included."""
    if not isinstance(error, RuntimeError) or is_device_mismatch(error):
        return False
    text = str(error).lower()
    return type(error).__name__ in _CARD_FAILURE_TYPES or any(word in text for word in _CARD_FAILURE_WORDS)


def release_card() -> None:
    """Give cached card memory back to the other programs that use the card."""
    try:
        _torch().cuda.empty_cache()
    except Exception as exc:
        logger.warning("Could not release card memory: %s", type(exc).__name__)


def _load_for_the_card(load: Callable):
    """One new model, on the card; ``None``, with nothing of it kept, when it cannot be moved there."""
    model = load()
    try:
        model.to(CARD)
        return model
    except Exception as exc:
        logger.warning("The model could not be moved back to the card: %s", type(exc).__name__)
        traceback.clear_frames(exc.__traceback__)
    model = None  # a move that failed part way leaves it unusable; dropped before its memory is given back
    release_card()
    return None


class Placement:
    """Which device the model is on, what went wrong there, and when the card is tried again.

    A ``load`` argument returns a new model on the processor. An ``adopt`` argument makes the worker serve one and
    drop what was computed for the one before.
    """

    def __init__(self, min_free_mb: int, retry_seconds: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.device: str = CPU
        self.note: Optional[str] = None  # why the card is not used
        # A fault of the program, for the health answer. Kept until a restart: no move of the model repairs it.
        self.fault: Optional[str] = None
        self.generation = 0  # changes with every move, so a render can tell that the model moved under it
        self._min_free_mb = min_free_mb
        self._retry_seconds = retry_seconds
        self._clock = clock
        self._rest_began: Optional[float] = None  # None until a model was loaded or moved
        self._lock = threading.Lock()

    def load(self, load: Callable):
        """The first model, on the best device now."""
        model, self.device, self.note = load_on_best_device(load, self._min_free_mb)
        self._rest_began = self._clock()
        return model

    def _move(self, model, device: str, adopt: Callable) -> None:
        self.generation += 1  # before and after: a render that starts during the swap also sees a change
        adopt(model)
        self.device = device
        self.generation += 1
        self._rest_began = self._clock()

    def fall_back(self, error: Exception, since: int, load: Callable, adopt: Callable) -> bool:
        """After a failed render that began at generation *since*: True when it is worth rendering again."""
        if since != self.generation:
            return True  # the model moved during this render
        if is_device_mismatch(error):
            self.fault = "the model and its input were on different devices"
            logger.error("Speech failed with a device mismatch, a fault of the program: %s", error)
            return False
        if not is_card_failure(error):
            return False
        with self._lock:  # the first failing render reloads; the others find it done and only render again
            if self.device == CARD and since == self.generation:
                self.note = f"the card failed ({type(error).__name__})"
                logger.warning("Speech moves to the processor: %s", self.note)
                traceback.clear_frames(error.__traceback__)  # the failed render's tensors are on the card
                self._move(load(), CPU, adopt)
                release_card()  # after the model on the card and its voice states were dropped
        return True

    def _card_is_due(self) -> bool:
        """True when the model is off the card and the card has rested."""
        began = self._rest_began
        if self.device == CARD or self._retry_seconds <= 0 or began is None:
            return False
        return self._clock() - began >= self._retry_seconds

    def try_card_again(self, load: Callable, adopt: Callable) -> None:
        """Move back to the card once it has rested; the model in use stays until a new one is on the card."""
        if not self._card_is_due():
            return
        if not self._lock.acquire(blocking=False):
            return  # another render is at it
        try:
            if not self._card_is_due():
                return  # another render finished a try between the question and the lock
            self._rest_began = self._clock()
            if card_refusal(self._min_free_mb) is None:
                model = _load_for_the_card(load)  # one load only: a request is waiting
                if model is not None:
                    self.note = None
                    self._move(model, CARD, adopt)
                    logger.info("Speech is back on the card")
        except Exception as exc:
            logger.warning("The card could not be tried again: %s", type(exc).__name__)
        finally:
            self._lock.release()


def on_host(audio):
    """*audio* in host memory, where numpy can read it."""
    return audio.cpu() if hasattr(audio, "cpu") else audio


def rendered(render: Callable, fall_back: Callable[[Exception], bool]):
    """``render()``, once more when *fall_back* says it moved off a failed card."""
    try:
        return render()
    except Exception as error:
        if not fall_back(error):
            raise
        return render()


def streamed(render: Callable[[], Iterator], fall_back: Callable[[Exception], bool]) -> Iterator:
    """The chunks of ``render()``, started again after a card failure only while none has been sent."""
    sent = False
    try:
        with closing(render()) as chunks:
            for chunk in chunks:
                sent = True
                yield chunk
    except Exception as error:
        if not fall_back(error) or sent:  # the fallback first: the next request must not meet the failed card
            raise
        with closing(render()) as chunks:
            yield from chunks
