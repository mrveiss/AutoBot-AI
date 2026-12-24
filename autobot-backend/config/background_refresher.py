# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One daemon thread that reads requested config keys, so an event loop never waits for them (#18998)."""

from __future__ import annotations

import logging  # stdlib: config is on the logging-manager init path (GH#7765)
import threading
from typing import Callable

logger = logging.getLogger(__name__)


class BackgroundRefresher:
    """Calls *read* for every requested key on one thread that ends when nothing is left to read.

    Requesting a key that is already waiting adds nothing.
    """

    def __init__(self, read: Callable[[str], None], name: str) -> None:
        self._read = read
        self._name = name
        self._lock = threading.Lock()
        self._pending: set[str] = set()
        self._thread: threading.Thread | None = None

    def request(self, key: str) -> None:
        """Have *key* read soon; returns without waiting for it."""
        with self._lock:
            self._pending.add(key)
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._drain, name=self._name, daemon=True)
            self._thread.start()

    def reset_after_fork(self) -> None:
        """Forget the parent's thread, and its lock, which that thread may have held at the fork."""
        self._lock = threading.Lock()
        self._pending = set()
        self._thread = None

    def wait_idle(self, timeout: float) -> bool:
        """Wait until every requested key was read; False when that took longer than *timeout*."""
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
        return thread is None or not thread.is_alive()

    def _drain(self) -> None:
        while True:
            with self._lock:
                if not self._pending:
                    self._thread = None
                    return
                key = self._pending.pop()
            try:
                self._read(key)
            except Exception as e:
                logger.warning("Background config read failed for %s: %s", key, e)
