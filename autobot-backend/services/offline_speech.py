# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one owner of the offline speech engine, pyttsx3 (#23678).

pyttsx3 caches one engine per driver and ``runAndWait`` is not thread-safe, so two independent owners shared
state they did not know about. Every caller now goes through this module, which applies its settings per call
under one lock: one call at a time in this process, whichever event loop asks. A caller waits for its turn on its
event loop, holding no thread, and gives its place up when it is cancelled. The lock is per process.
"""

import asyncio
import os
import tempfile
import threading
import time
from collections.abc import Callable
from typing import Any

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.singleton_factory import lazy_singleton

logger = get_logger(__name__)

DEFAULT_RATE = 150
DEFAULT_VOLUME = 1.0
#: How often a waiting caller looks whether the engine is free.
_POLL_SECONDS = 0.05


class OfflineSpeechUnavailable(RuntimeError):
    """pyttsx3 is not installed, or the host has no usable speech driver."""


class OfflineSpeechEngine:
    """Lazy pyttsx3 wrapper: speak on this host's audio device, or synthesize WAV bytes."""

    def __init__(self) -> None:
        self._engine: Any | None = None
        self._failed = False
        self._lock = threading.Lock()  # held while speaking
        self._load_lock = threading.Lock()  # held only while initialising, so a status read never waits on speech

    @property
    def available(self) -> bool:
        """True when the engine initialised (the first call initialises it)."""
        return self._load() is not None

    def _load(self) -> Any | None:
        """Initialise once."""
        with self._load_lock:
            if self._engine is None and not self._failed:
                try:
                    import pyttsx3

                    self._engine = pyttsx3.init()
                    logger.info("pyttsx3 offline speech engine initialised")
                except Exception as exc:  # ImportError, or a driver/OS error from init()
                    logger.warning("Offline speech engine unavailable: %s", exc)
                    self._failed = True
            return self._engine

    async def _when_free(self, call: Callable[..., Any], *args: Any, limit: float | None = None) -> Any:
        """*call* in a worker thread once no other call holds the engine.

        The thread that makes the call frees the engine, so a caller that is cancelled, or that stops waiting after
        *limit* seconds, never frees an engine that is still working.
        """
        deadline = time.monotonic() + float(env("AUTOBOT_OFFLINE_SPEECH_WAIT_SECONDS"))
        while not self._lock.acquire(blocking=False):
            if time.monotonic() >= deadline:
                raise OfflineSpeechUnavailable("The offline speech engine is busy and did not free up in time")
            await asyncio.sleep(_POLL_SECONDS)
        running = asyncio.get_running_loop().run_in_executor(None, self._then_free, call, args)
        running.add_done_callback(lambda done: done.cancelled() or done.exception())  # also where nobody waits
        try:
            return await asyncio.wait_for(asyncio.shield(running), limit)
        except asyncio.TimeoutError:
            raise OfflineSpeechUnavailable("The offline speech engine did not finish in time") from None

    def _then_free(self, call: Callable[..., Any], args: tuple) -> Any:
        """*call*, then the engine is free again; the caller took the speaking lock."""
        try:
            return call(*args)
        finally:
            self._lock.release()

    def _configured(self, rate: float, volume: float) -> Any:
        """The engine with *rate* and *volume* applied; the caller holds the speaking lock."""
        engine = self._load()
        if engine is None:
            raise OfflineSpeechUnavailable(
                "The offline speech engine is not available: install pyttsx3 and a speech driver"
            )
        engine.setProperty("rate", rate)
        engine.setProperty("volume", volume)
        return engine

    async def speak(self, text: str, rate: float = DEFAULT_RATE, volume: float = DEFAULT_VOLUME) -> None:
        """Say *text* on this host's audio device; it takes as long as the text does."""
        await self._when_free(self._say, text, rate, volume)

    async def synthesize_wav(self, text: str, rate: float = DEFAULT_RATE, volume: float = DEFAULT_VOLUME) -> bytes:
        """*text* as WAV bytes; an engine that hangs is given up on."""
        limit = float(env("AUTOBOT_OFFLINE_SPEECH_WAIT_SECONDS"))
        return await self._when_free(self._render, text, rate, volume, limit=limit)

    def _say(self, text: str, rate: float, volume: float) -> None:
        engine = self._configured(rate, volume)
        engine.say(text)
        engine.runAndWait()

    def _render(self, text: str, rate: float, volume: float) -> bytes:
        with tempfile.TemporaryDirectory() as work_dir:
            engine = self._configured(rate, volume)
            path = os.path.join(work_dir, "speech.wav")
            engine.save_to_file(text, path)
            engine.runAndWait()
            with open(path, "rb") as fh:
                return fh.read()


get_offline_speech_engine = lazy_singleton(OfflineSpeechEngine)
