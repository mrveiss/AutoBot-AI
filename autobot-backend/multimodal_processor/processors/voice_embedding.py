# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The wav2vec2 embedding of a clip, loaded and run with the shared fallback to the processor (#24181, #20095).

Loading and running block, so a caller on the event loop uses a worker thread.
"""

import threading
import time
from functools import partial
from typing import Any

import numpy as np

from llm_shared.torch_loader import lazy_torch
from media.audio import cpu_fallback

_MODEL_ID = "facebook/wav2vec2-base-960h"


class _Placed:
    """What :mod:`media.audio.cpu_fallback` moves between devices: a ``model`` and the ``device`` it is on."""

    def __init__(self, model: Any, device: Any) -> None:
        self.model, self.device = model, device


class VoiceEmbedder:
    """One verified wav2vec2 model and its input processor."""

    def __init__(self, processor_class: Any, model_class: Any, *, card: bool) -> None:
        from autobot_shared.pinned_model_registry import load_verified

        self._model_class, self._card, self._lock = model_class, card, threading.Lock()
        self.processor, self._placed = load_verified(  # #17124: nothing is kept unless it verifies
            _MODEL_ID,
            lambda revision: processor_class.from_pretrained(_MODEL_ID, revision=revision, use_fast=True),
            self._build,
        )

    @property
    def model(self) -> Any:
        return self._placed.model

    def _device_kwargs(self) -> dict:
        return {"device": "cuda"} if self._card else {}

    def _build(self, revision: str, off_card: bool = False) -> Any:
        def build(on_cpu: bool) -> _Placed:
            torch = lazy_torch()
            on_card = cpu_fallback.load_kwargs(self._device_kwargs, on_cpu)["device"] == "cuda"
            device = "cuda" if on_card else "cpu"
            dtype = torch.float16 if on_card else torch.float32
            model = self._model_class.from_pretrained(_MODEL_ID, revision=revision, torch_dtype=dtype).to(device)
            model.eval()
            return _Placed(model, torch.device(device))

        again = partial(cpu_fallback.load_again, _MODEL_ID, lambda _id, pinned: self._build(pinned, off_card=True))
        return cpu_fallback.build_with_fallback(build, again, off_card)

    def _run(self, inputs: Any, placed: _Placed) -> np.ndarray:
        torch = lazy_torch()
        self._placed = placed  # a model built again takes the place of one that could not be moved
        on_card = str(placed.device).startswith("cuda")
        with torch.no_grad(), torch.autocast(device_type="cuda", dtype=torch.float16, enabled=on_card):
            moved = {name: value.to(placed.device) for name, value in inputs.items()}
            hidden = placed.model.wav2vec2(**moved).last_hidden_state
            return torch.mean(hidden, dim=1).cpu().numpy()

    def embed(self, audio: np.ndarray, sampling_rate: int, wait_seconds: float) -> np.ndarray:
        """The mean hidden state of *audio*, once more on the processor if the card fails. BLOCKING.

        ``TimeoutError`` when the model is not free within *wait_seconds*, preparing the input included.
        """
        until = time.monotonic() + wait_seconds
        inputs = self.processor(audio, sampling_rate=sampling_rate, return_tensors="pt", padding=True)
        left = until - time.monotonic()
        if left <= 0 or not self._lock.acquire(timeout=left):  # the caller has stopped waiting: leave the card alone
            raise TimeoutError("no time left for the embedding")
        try:  # one clip at a time: a fallback moves the model itself
            return cpu_fallback.retry_on_cpu(self._placed, partial(self._run, inputs), lambda _moving: None)
        finally:
            self._lock.release()
