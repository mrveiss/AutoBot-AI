# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one owner of the offline speech engine, pyttsx3 (#23678).

pyttsx3 caches one engine per driver and ``runAndWait`` is not thread-safe, so two independent owners shared
state they did not know about. Every caller now goes through this module, which applies its settings per call
under one lock. All methods BLOCK: call them through ``asyncio.to_thread``.
"""

import contextlib
import os
import tempfile
import threading
from typing import Any, Iterator

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.singleton_factory import lazy_singleton

logger = get_logger(__name__)

DEFAULT_RATE = 150
DEFAULT_VOLUME = 1.0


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

    @contextlib.contextmanager
    def _exclusive(self) -> Iterator[None]:
        """The speaking lock, or :class:`OfflineSpeechUnavailable` when another call holds it too long."""
        if not self._lock.acquire(timeout=float(env("AUTOBOT_OFFLINE_SPEECH_WAIT_SECONDS"))):
            raise OfflineSpeechUnavailable("The offline speech engine is busy and did not free up in time")
        try:
            yield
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

    def speak(self, text: str, rate: float = DEFAULT_RATE, volume: float = DEFAULT_VOLUME) -> None:
        """Say *text* on this host's audio device."""
        with self._exclusive():
            engine = self._configured(rate, volume)
            engine.say(text)
            engine.runAndWait()

    def synthesize_wav(self, text: str, rate: float = DEFAULT_RATE, volume: float = DEFAULT_VOLUME) -> bytes:
        """*text* as WAV bytes."""
        with self._exclusive(), tempfile.TemporaryDirectory() as work_dir:
            engine = self._configured(rate, volume)
            path = os.path.join(work_dir, "speech.wav")
            engine.save_to_file(text, path)
            engine.runAndWait()
            with open(path, "rb") as fh:
                return fh.read()


get_offline_speech_engine = lazy_singleton(OfflineSpeechEngine)
