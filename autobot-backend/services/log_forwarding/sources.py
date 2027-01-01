# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What is forwarded: the application's log files and AutoBot's containers (#24415)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import threading
from pathlib import Path
from typing import Any, BinaryIO, Callable, Dict, List, Optional, Tuple

from autobot_shared.log_dir import resolve_logs_dir
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from services.log_forwarding.settings import SEND_TIMEOUT_S

logger = get_logger(__name__)

#: (file in the log directory, source name it is forwarded under)
LOG_FILES = (("backend.log", "Backend-File"), ("frontend.log", "Frontend-File"), ("system.log", "System-File"))
_CONTAINER_WORDS = ("redis", "seq", "playwright", "npu", "ai-stack")
_POLL_S = 0.2
_CHUNK_BYTES = 65536
_MAX_LINE_BYTES = 65536  # a longer line is forwarded in pieces, so a file with no newline cannot fill memory

#: message, level, source, properties
Emit = Callable[[str, str, str, Dict[str, Any]], None]


def _level_in_text(line: str) -> str:
    upper = line.upper()
    if any(word in upper for word in ("ERROR", "EXCEPTION", "FATAL", "FAILED")):
        return "Error"
    if "WARN" in upper:
        return "Warning"
    return "Debug" if "DEBUG" in upper else "Information"


def parse_log_line(line: str) -> Tuple[str, str, Dict[str, Any]]:
    """(message, level, properties) of one log line, JSON or plain text."""
    if line.startswith("{"):
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict):
            level = data.get("level", data.get("levelname", "Information"))
            rest = {k: v for k, v in data.items() if k not in ("message", "level", "levelname")}
            return str(data.get("message", line)), str(level), rest
    return line, _level_in_text(line), {}


class FileTail:
    """The new lines of one file, across rotation and truncation. Its methods block: call them in a thread."""

    def __init__(self, path: Path):
        self.path = path
        self._handle: Optional[BinaryIO] = None
        self._partial = b""
        self._from_end = True

    def open(self) -> bool:
        """Open at the end the first time; a file that appears or is replaced later is read whole."""
        from_end, self._from_end = self._from_end, False
        try:
            self._handle = open(self.path, "rb")
        except OSError:
            return False
        if from_end:
            self._handle.seek(0, os.SEEK_END)
        return True

    def close(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None

    def _replaced(self) -> bool:
        try:
            now = os.stat(self.path)
        except OSError:
            return False  # renamed away and not made again yet: keep the old one
        held = os.fstat(self._handle.fileno())
        return now.st_ino != held.st_ino or now.st_size < self._handle.tell()

    def _split(self, data: bytes, final: bool) -> List[str]:
        *lines, self._partial = (self._partial + data).split(b"\n")
        if final or len(self._partial) > _MAX_LINE_BYTES:
            lines.append(self._partial)
            self._partial = b""
        decoded = (line.decode("utf-8", errors="replace").strip() for line in lines)
        return [line for line in decoded if line]

    def read_lines(self) -> List[str]:
        """The complete lines written since the last call, a bounded amount at a time."""
        if self._handle is None and not self.open():
            return []
        if chunk := self._handle.read(_CHUNK_BYTES):
            return self._split(chunk, final=False)
        if not self._replaced():
            return []
        lines = self._split(self._handle.read(), final=True)  # written between the read and the rename
        self.close()
        return lines


class _ContainerStreams:
    """Follows AutoBot's containers, one thread each; the Docker SDK only blocks."""

    def __init__(self, emit: Emit):
        self._emit = emit
        self._streams: list = []
        self._stopping = threading.Event()

    def _find(self) -> list:
        try:
            import docker
        except ImportError:
            return []
        try:
            containers = docker.from_env().containers.list()
        except Exception as exc:
            logger.info("Log forwarding: no container logs, Docker is not reachable: %s", describe_failure(exc))
            return []
        names = ((c, c.name.lower()) for c in containers)
        return [c for c, n in names if n.startswith("autobot") or any(word in n for word in _CONTAINER_WORDS)]

    async def _accept(self, *line: Any) -> None:
        self._emit(*line)

    def _follow(self, container: Any, loop: asyncio.AbstractEventLoop) -> None:
        try:
            stream = container.logs(stream=True, follow=True, timestamps=True, tail=0)
            self._streams.append(stream)
            image = container.image.tags[0] if container.image.tags else "unknown"
            properties = {"ContainerID": container.id[:12], "ContainerName": container.name, "Image": image}
            for raw in stream:
                if self._stopping.is_set():
                    break
                _, _, message = raw.decode("utf-8", errors="replace").strip().partition(" ")  # after the timestamp
                if message:
                    handed = self._accept(
                        message,
                        _level_in_text(message),
                        f"Docker-{container.name}",
                        {**properties, "LogType": "DockerContainer"},
                    )
                    # Waiting for the loop keeps a chatty container from piling up lines.
                    asyncio.run_coroutine_threadsafe(handed, loop).result(SEND_TIMEOUT_S)
        except Exception as exc:
            if not self._stopping.is_set():
                logger.warning("Log forwarding: a container's log stream ended: %s", describe_failure(exc))

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        self._stopping.clear()
        for container in await asyncio.to_thread(self._find):
            threading.Thread(target=self._follow, args=(container, loop), daemon=True).start()

    def stop(self) -> None:
        self._stopping.set()
        for stream in self._streams:
            with contextlib.suppress(Exception):
                stream.close()
        self._streams = []


class LogSources:
    """Every place lines are read from, handing each to ``emit`` on the event loop."""

    def __init__(self, emit: Emit, logs_dir: Optional[Path] = None, containers: bool = True):
        self._emit = emit
        self._logs_dir = logs_dir
        self._containers = _ContainerStreams(emit) if containers else None
        self._stopping = asyncio.Event()
        self._tasks: List[asyncio.Task] = []

    async def _tail(self, tail: FileTail, source: str) -> None:
        try:
            while not self._stopping.is_set():
                lines = await asyncio.to_thread(tail.read_lines)
                for line in lines:
                    message, level, properties = parse_log_line(line)
                    self._emit(message, level, source, properties)
                if not lines:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._stopping.wait(), _POLL_S)
        except Exception as exc:
            logger.error("Log forwarding: stopped reading %s: %s", tail.path.name, describe_failure(exc))
        finally:
            tail.close()

    async def start(self) -> None:
        """Open every file before returning, so no line written after this call is missed."""
        self._stopping.clear()
        logs_dir = self._logs_dir or resolve_logs_dir()
        for name, source in LOG_FILES:
            tail = FileTail(logs_dir / name)
            await asyncio.to_thread(tail.open)
            self._tasks.append(asyncio.create_task(self._tail(tail, source)))
        if self._containers:
            await self._containers.start()

    async def stop(self) -> None:
        self._stopping.set()
        if self._containers:
            self._containers.stop()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
