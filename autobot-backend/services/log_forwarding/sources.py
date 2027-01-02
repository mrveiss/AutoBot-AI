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
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Callable, Dict, Iterable, Iterator, List, Optional, Tuple

from autobot_shared.log_dir import resolve_logs_dir
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.ssot_constants import TimingConstants
from services.log_forwarding.destination_config import level_in_text
from services.log_forwarding.settings import SEND_TIMEOUT_S
from services.log_forwarding.text_guard import (
    CUT_MARKER,
    MARKER_OVERLAP,
    MAX_LINE_BYTES,
    PrivateKeyMask,
    cut_line,
)

logger = get_logger(__name__)

#: (file in the log directory, source name it is forwarded under)
LOG_FILES = (("backend.log", "Backend-File"), ("frontend.log", "Frontend-File"), ("system.log", "System-File"))
_CONTAINER_WORDS = ("redis", "seq", "playwright", "npu", "ai-stack")
_POLL_S = 0.2
_CHUNK_BYTES = 65536
_RESCAN_S = TimingConstants.SHORT_TIMEOUT  # how often containers started since are looked for
_LOOKBACK_LINES = 1000  # of a container's earlier output, read again at each attach

#: message, level, source, properties
Emit = Callable[[str, str, str, Dict[str, Any]], None]


def _guarded(line: bytes, mask: PrivateKeyMask) -> str:
    """One raw line as it may be looked at: cut if over-long, and without private key material."""
    masked = mask.mask(line.decode("utf-8", errors="replace").strip())  # the whole line, then the cut
    head, rest = cut_line(masked.encode("utf-8"))
    text = head.decode("utf-8", errors="replace")
    return text + CUT_MARKER if rest else text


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
    return line, level_in_text(line), {}


def _stamped(line: bytes) -> Tuple[Optional[datetime], bytes]:
    """(time, text) of a Docker log line; without a time stamp in front, all of it is the text."""
    word, _, text = line.partition(b" ")
    try:
        written = re.sub(r"(\.\d{6})\d+", r"\1", word.decode("ascii")).replace("Z", "+00:00")
        moment = datetime.fromisoformat(written)
    except ValueError:
        return None, line
    return (moment, text) if moment.tzinfo else (None, line)


def _whole_lines(pieces: Iterable[bytes], mask: PrivateKeyMask) -> Iterator[bytes]:
    """The lines of a stream that may give them in pieces (a container with a terminal does).

    An over-long one is given up to the limit; ``mask`` only follows the rest of it.
    """
    held, dropping = bytearray(), False
    for piece in pieces:
        while piece:
            head, newline, piece = piece.partition(b"\n")
            if dropping:
                mask.skim(head.decode("utf-8", errors="replace"))
                if newline:
                    dropping = False
                    mask.end_line()
                continue
            held += head
            if newline or len(held) > MAX_LINE_BYTES:
                yield bytes(held)
                if not newline:
                    mask.skim(held[-MARKER_OVERLAP:].decode("utf-8", errors="replace"))
                    dropping = True
                held.clear()
    if held:
        yield bytes(held)


class FileTail:
    """The new lines of one file, across rotation and truncation. Its methods block: call them in a thread."""

    def __init__(self, path: Path):
        self.path = path
        self._handle: Optional[BinaryIO] = None
        self._partial = b""
        self._dropping = False  # inside a line whose beginning has been sent
        self._mask = PrivateKeyMask()
        self._from_end = True

    def open(self) -> bool:
        """Open at the end the first time; a file that appears or is replaced later is read whole."""
        from_end, self._from_end = self._from_end, False
        try:
            self._handle = open(self.path, "rb")
        except OSError:
            return False
        if from_end:
            self._skip_to_end()
        return True

    def _skip_to_end(self) -> None:
        end = self._handle.seek(0, os.SEEK_END)
        start = self._handle.seek(max(0, end - MAX_LINE_BYTES))
        *lines, self._partial = self._handle.read(end - start).split(b"\n")
        for line in lines:
            _guarded(line, self._mask)  # not sent: the mask only learns where it is
        if start and not lines:  # inside one very long line: its rest is not sent either
            self._mask.skim(self._partial.decode("utf-8", errors="replace"))
            self._partial, self._dropping = b"", True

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
        if self._dropping:
            rest, newline, data = data.partition(b"\n")
            self._mask.skim(rest.decode("utf-8", errors="replace"))
            self._dropping = not newline and not final  # the next file's first line is its own
            if not newline:
                return []
            self._mask.end_line()
        *lines, self._partial = (self._partial + data).split(b"\n")
        cut_off = b""
        if final or len(self._partial) > MAX_LINE_BYTES:  # no newline in sight: send its start, drop the rest
            lines.append(self._partial)
            cut_off = b"" if final else self._partial
            self._dropping = not final
            self._partial = b""
        texts = [text for line in lines if (text := _guarded(line, self._mask))]
        if cut_off:  # a marker may be parted by where the reading stopped
            self._mask.skim(cut_off[-MARKER_OVERLAP:].decode("utf-8", errors="replace"))
        return texts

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
        self._client: Any = None
        self._followed: Dict[str, Any] = {}  # container id -> its open stream, or None while it opens
        self._stopping = threading.Event()
        self._scanner: Optional[asyncio.Task] = None
        self._unreachable_told = False
        self._started = datetime.now(timezone.utc)  # lines written before forwarding started are not sent
        self._seen: Dict[str, datetime] = {}  # container id -> the latest time stamp read from it

    def _find(self) -> list:
        try:
            import docker
        except ImportError:
            return []
        try:
            self._client = self._client or docker.from_env()
            containers = self._client.containers.list()
        except Exception as exc:
            if not self._unreachable_told:
                logger.info("Log forwarding: no container logs, Docker is not reachable: %s", describe_failure(exc))
            self._unreachable_told = True
            return []
        names = ((c, c.name.lower()) for c in containers)
        return [c for c, n in names if n.startswith("autobot") or any(word in n for word in _CONTAINER_WORDS)]

    async def _accept(self, stopping: threading.Event, *line: Any) -> None:
        if not stopping.is_set():
            self._emit(*line)

    def _hand_over(self, container: Any, message: str, loop: Any, stopping: threading.Event) -> None:
        image = container.image.tags[0] if container.image.tags else "unknown"
        properties = {"ContainerID": container.id[:12], "ContainerName": container.name, "Image": image}
        properties["LogType"] = "DockerContainer"
        handed = self._accept(stopping, message, level_in_text(message), f"Docker-{container.name}", properties)
        # Waiting for the loop keeps a chatty container from piling up lines.
        try:
            asyncio.run_coroutine_threadsafe(handed, loop).result(SEND_TIMEOUT_S)
        except TimeoutError:
            logger.warning("Log forwarding: the backend is busy, still following %s", container.name)

    def _follow(self, container: Any, loop: asyncio.AbstractEventLoop, stopping: threading.Event) -> None:
        try:
            mask, seen = PrivateKeyMask(), self._seen
            after = max(seen.get(container.id, self._started), self._started)  # not later: sent, or too old
            # One stream for what was there and what follows, so that nothing falls between the two.
            stream = container.logs(stream=True, follow=True, timestamps=True, tail=_LOOKBACK_LINES)
            if not stopping.is_set():
                self._followed[container.id] = stream
            if stopping.is_set():  # stopped while the stream was opening
                stream.close()
                return
            for raw in _whole_lines(stream, mask):
                if stopping.is_set():
                    break
                try:
                    stamp, text = _stamped(raw.strip())
                    if stamp:
                        seen[container.id] = max(stamp, seen.get(container.id, stamp))
                    # An earlier line goes through the mask and is not sent.
                    if (message := _guarded(text, mask)) and (stamp is None or stamp > after):
                        self._hand_over(container, message, loop, stopping)
                except Exception as exc:
                    logger.warning("Log forwarding skipped a container line: %s", describe_failure(exc))
        except Exception as exc:
            if not stopping.is_set():
                logger.warning("Log forwarding: a container's log stream ended: %s", describe_failure(exc))
        finally:
            if not stopping.is_set():
                self._followed.pop(container.id, None)  # looked for again at the next scan

    async def _scan(self, stopping: threading.Event) -> None:
        loop = asyncio.get_running_loop()
        while not stopping.is_set():
            for container in await asyncio.to_thread(self._find):
                if container.id not in self._followed and not stopping.is_set():
                    self._followed[container.id] = None
                    threading.Thread(target=self._follow, args=(container, loop, stopping), daemon=True).start()
            await asyncio.sleep(_RESCAN_S)

    async def start(self) -> None:
        self._stopping = threading.Event()  # each start has its own, so an old thread stays stopped
        self._followed, self._seen, self._started = {}, {}, datetime.now(timezone.utc)
        self._scanner = asyncio.create_task(self._scan(self._stopping))

    async def stop(self) -> None:
        self._stopping.set()
        if self._scanner is not None:
            self._scanner.cancel()
            await asyncio.gather(self._scanner, return_exceptions=True)
        for stream in list(self._followed.values()):
            with contextlib.suppress(Exception):
                if stream is not None:
                    stream.close()


class LogSources:
    """Every place lines are read from, handing each to ``emit`` on the event loop."""

    def __init__(self, emit: Emit, logs_dir: Optional[Path] = None, containers: bool = True):
        self._emit = emit
        self._logs_dir = logs_dir
        self._containers = _ContainerStreams(emit) if containers else None
        self._stopping = asyncio.Event()
        self._tasks: List[asyncio.Task] = []
        self.skipped = 0  # lines that could not be handed on

    def _hand_on(self, line: str, source: str) -> None:
        try:
            message, level, properties = parse_log_line(line)
            self._emit(message, level, source, properties)
        except Exception as exc:  # one line must not end the file's tail
            self.skipped += 1
            if self.skipped % 1000 == 1:
                logger.warning("Log forwarding skipped %d lines, the last: %s", self.skipped, describe_failure(exc))

    async def _tail(self, tail: FileTail, source: str) -> None:
        failing = False
        try:
            while not self._stopping.is_set():
                try:
                    lines, failing = await asyncio.to_thread(tail.read_lines), False
                except Exception as exc:
                    if not failing:
                        logger.error("Log forwarding cannot read %s: %s", tail.path.name, describe_failure(exc))
                    lines, failing = [], True
                for line in lines:
                    self._hand_on(line, source)
                if not lines:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._stopping.wait(), _POLL_S)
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
            await self._containers.stop()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
