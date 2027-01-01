# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Record on which thread each call of a synchronous stand-in ran (#24525)."""

import threading


class ThreadRecorder:
    """Forwards to *inner* and notes ``(method, thread id)`` for every method call."""

    def __init__(self, inner):
        self._inner = inner
        self.calls: list[tuple[str, int]] = []

    def __getattr__(self, name):
        attr = getattr(self._inner, name)
        if not callable(attr):
            return attr

        def _recorded(*args, **kwargs):
            self.calls.append((name, threading.get_ident()))
            return attr(*args, **kwargs)

        return _recorded

    def names(self) -> list[str]:
        """The method names, in call order."""
        return [name for name, _ in self.calls]

    def on_this_thread(self) -> list[str]:
        """The calls that ran on the calling thread; on an event loop that means they blocked it."""
        return [name for name, thread in self.calls if thread == threading.get_ident()]
