# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Download a pinned speech model file by file, so that it can be stopped and continued (#24022).

Each file is written to a partial folder, continued with ``Range``, checked against its pinned size
and sha256, and only then moved into the model cache: a load never sees an unchecked file. The hub
library is not used because it starts a stopped file again from nothing.
"""

from __future__ import annotations

import asyncio
import errno
import os
from pathlib import Path
from typing import Awaitable, Callable

import aiohttp

from autobot_shared.env_registry import env
from autobot_shared.pinned_model_registry import PinnedFile, file_matches_pin, get_pinned_revision
from autobot_shared.security.ssrf_guard import SSRFError, pinned_request_with_redirects
from media.audio.disk_reserve import DiskReserveError, full_disk_is_a_reserve_error, require_disk_reserve
from media.audio.speech_models import SpeechModel, hub_endpoint, partial_dir, snapshot_dir

_CHUNK = 1024 * 1024
_CONNECT_SECONDS = 30.0

#: Why a download failed; the page has a sentence for each.
NO_NETWORK = "no_network"
BLOCKED = "blocked_address"
DISK_FULL = "disk_full"
CHECKSUM = "checksum"
NOT_WRITABLE = "not_writable"
SERVER = "server"
FAILED = "failed"


class DownloadError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class DownloadStopped(RuntimeError):
    """A person asked for the download to stop; what arrived is kept."""


#: Told how many bytes of the model are on disk; answers False to stop.
Checkpoint = Callable[[int], bool]


def _url(model_id: str, name: str) -> str:
    return f"{hub_endpoint()}/{model_id}/resolve/{get_pinned_revision(model_id)}/{name}"


def _request_headers(offset: int, etag: str) -> dict[str, str]:
    headers = {"Accept-Encoding": "identity"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
        if etag and not etag.startswith("W/"):
            headers["If-Range"] = etag
    return headers


def _continues(resp: aiohttp.ClientResponse, offset: int, etag: str) -> bool:
    """Whether this answer is the rest of the same file from *offset*."""
    if resp.status != 206:
        return False
    if etag and resp.headers.get("ETag", "") != etag:
        return False
    return resp.headers.get("Content-Range", "").startswith(f"bytes {offset}-")


def _append(fh, part: Path, chunk: bytes) -> None:
    require_disk_reserve(str(part.parent), len(chunk))
    fh.write(chunk)


async def _write_body(resp, part: Path, offset: int, size: int, report: Checkpoint) -> None:
    """Append the body to *part* from *offset* (0 starts the file again)."""
    fh = await asyncio.to_thread(open, part, "ab" if offset else "wb")
    try:
        async for chunk in resp.content.iter_chunked(_CHUNK):
            offset += len(chunk)
            if offset > size:
                raise DownloadError(CHECKSUM)
            await asyncio.to_thread(_append, fh, part, chunk)
            if not report(offset):
                raise DownloadStopped()
    finally:
        await asyncio.to_thread(fh.close)


def _size(path: Path) -> int:
    """The bytes of *path* on disk, 0 when there is none."""
    return path.stat().st_size if path.exists() else 0


def _resume_point(part: Path, etag_file: Path) -> tuple[int, str]:
    offset = _size(part)
    return offset, etag_file.read_text(encoding="utf-8") if offset and etag_file.exists() else ""


def _clear_oversized(part: Path, size: int) -> int:
    """The bytes to continue from, once the folder exists and a part that cannot be right is gone."""
    part.parent.mkdir(parents=True, exist_ok=True)
    if _size(part) > size:
        part.unlink()
    return _size(part)


async def _fetch_once(url: str, part: Path, pinned: PinnedFile, report: Checkpoint) -> bool:
    """One request for the rest of *part*; False when the partial file was dropped and it must start again."""
    etag_file = part.with_name(part.name + ".etag")
    offset, etag = await asyncio.to_thread(_resume_point, part, etag_file)
    stall = float(env("AUTOBOT_STT_MODEL_DOWNLOAD_STALL_SECONDS"))
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=_CONNECT_SECONDS, sock_read=stall)
    async with pinned_request_with_redirects(
        "GET", url, headers=_request_headers(offset, etag), timeout=timeout
    ) as resp:
        if offset and resp.status != 200 and not _continues(resp, offset, etag):
            if resp.status not in (206, 416):
                raise DownloadError(SERVER)
            await asyncio.to_thread(part.unlink, missing_ok=True)  # the file changed, or our part no longer fits it
            return False
        if resp.status not in (200, 206):
            raise DownloadError(SERVER)
        if resp.status == 200:
            offset = 0  # the range was ignored: the whole file is coming
        await asyncio.to_thread(etag_file.write_text, resp.headers.get("ETag", ""), encoding="utf-8")
        await _write_body(resp, part, offset, pinned.size, report)
    return True


async def _download_file(model_id: str, pinned: PinnedFile, report: Checkpoint) -> Path:
    """The checked partial file of *pinned*, fetching what is missing."""
    part = partial_dir(model_id) / pinned.name
    if await asyncio.to_thread(_clear_oversized, part, pinned.size) < pinned.size:
        url = _url(model_id, pinned.name)
        if not await _fetch_once(url, part, pinned, report) and not await _fetch_once(url, part, pinned, report):
            raise DownloadError(SERVER)
    if await asyncio.to_thread(_size, part) < pinned.size:
        raise DownloadError(NO_NETWORK)  # the connection ended early; the part is kept
    if not await asyncio.to_thread(file_matches_pin, part, pinned):
        await asyncio.to_thread(part.unlink, missing_ok=True)
        raise DownloadError(CHECKSUM)
    return part


async def _ready_parts(model: SpeechModel, report: Checkpoint) -> list[tuple[Path, Path]]:
    """``(partial, final)`` for every file that is not in the cache yet, each checked."""
    ready: list[tuple[Path, Path]] = []
    done = 0
    for pinned in model.files:
        final = snapshot_dir(model.model_id) / pinned.name
        if not await asyncio.to_thread(file_matches_pin, final, pinned):
            part = await _download_file(model.model_id, pinned, lambda got, base=done: report(base + got))
            ready.append((part, final))
        done += pinned.size
        if not report(done):
            raise DownloadStopped()
    return ready


def _publish(ready: list[tuple[Path, Path]]) -> None:
    """Move the checked files into the cache; the weights come last, so no partial model looks installed."""
    for part, final in ready:
        final.parent.mkdir(parents=True, exist_ok=True)
        os.replace(part, final)
        part.with_name(part.name + ".etag").unlink(missing_ok=True)


def _code_of(exc: BaseException) -> str:
    if isinstance(exc, DiskReserveError):
        return DISK_FULL
    if isinstance(exc, SSRFError):  # the guard refused the address, unless the name did not resolve at all
        return NO_NETWORK if isinstance(getattr(exc.__cause__, "__cause__", None), OSError) else BLOCKED
    if isinstance(exc, (aiohttp.ClientError, asyncio.TimeoutError, ConnectionError)):
        return NO_NETWORK
    if isinstance(exc, OSError) and exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        return NOT_WRITABLE
    return FAILED


async def download_model(
    model: SpeechModel, report: Checkpoint, confirm: Callable[[], Awaitable[bool]] | None = None
) -> None:
    """Bring *model* into the cache, continuing what is there.

    *confirm* is asked once before anything is published; True stops the download.
    Raises :class:`DownloadStopped`, or :class:`DownloadError` naming why.
    """
    try:
        with full_disk_is_a_reserve_error():
            ready = await _ready_parts(model, report)
            if confirm is not None and await confirm():
                raise DownloadStopped()
            await asyncio.to_thread(_publish, ready)
    except (DownloadError, DownloadStopped):
        raise
    except Exception as exc:
        raise DownloadError(_code_of(exc)) from exc
