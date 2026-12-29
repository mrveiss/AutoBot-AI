# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A speech model download is continued, checked and only then visible (#24022). No network."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import socket
import threading
from contextlib import asynccontextmanager

import aiohttp
import pytest

from autobot_shared.pinned_model_registry import PinnedFile
from autobot_shared.security.ssrf_guard import SSRFError
from media.audio import disk_reserve, model_download, speech_models

_CONTENT = {"config.json": b"{}" * 10, "model.safetensors": b"0123456789" * 100}
_WEIGHTS = _CONTENT["model.safetensors"]
_MODEL = speech_models.SpeechModel(
    "org/model",
    "lv",
    "Apache-2.0",
    (
        PinnedFile("config.json", 20),
        PinnedFile("model.safetensors", len(_WEIGHTS), hashlib.sha256(_WEIGHTS).hexdigest()),
    ),
)


class _Response:
    def __init__(self, status: int, body: bytes, headers: dict) -> None:
        self.status, self.headers, self._body = status, headers, body
        self.content = self

    async def iter_chunked(self, _size: int):
        for start in range(0, len(self._body), 100):
            yield self._body[start : start + 100]


class _Hub:
    """Serves ``content``; records what was asked."""

    def __init__(self) -> None:
        self.content = dict(_CONTENT)
        self.etag = '"one"'
        self.honour_range = True
        self.fail: Exception | None = None
        self.redirected = False  # the hub answers with a redirect to its file store
        self.hops: list[dict] = []
        self.asked: list[tuple[str, str]] = []

    @asynccontextmanager
    async def request(self, _method, url, *, headers, timeout):
        if self.fail:
            raise self.fail
        if self.redirected and "cdn.example" not in url:  # as the guard does: same headers, next hop
            async with self.request(
                _method, url.replace("hub.example", "cdn.example"), headers=headers, timeout=timeout
            ) as resp:
                yield resp
            return
        self.hops.append(dict(headers))
        name = url.rsplit("/", 1)[-1]
        body, wanted = self.content[name], headers.get("Range", "")
        self.asked.append((name, wanted))
        if wanted and self.honour_range and headers.get("If-Range") in (None, self.etag):
            start = int(wanted.removeprefix("bytes=").rstrip("-"))
            content_range = f"bytes {start}-{len(body) - 1}/{len(body)}"
            yield _Response(206, body[start:], {"ETag": self.etag, "Content-Range": content_range})
        else:
            yield _Response(200, body, {"ETag": self.etag})


@pytest.fixture
def hub(monkeypatch, tmp_path):
    served = _Hub()
    monkeypatch.setattr(speech_models, "model_cache_root", lambda: tmp_path)
    monkeypatch.setattr(speech_models, "get_pinned_revision", lambda _id: "rev")
    monkeypatch.setattr(model_download, "get_pinned_revision", lambda _id: "rev")
    monkeypatch.setattr(model_download, "hub_endpoint", lambda: "https://hub.example")
    monkeypatch.setattr(model_download, "pinned_request_with_redirects", served.request)
    monkeypatch.setattr(model_download, "require_disk_reserve", lambda *_: None)
    return served


def _final(name: str):
    return speech_models.snapshot_dir(_MODEL.model_id) / name


def _part(name: str):
    return speech_models.partial_dir(_MODEL.model_id) / name


async def _stop_in_the_weights(done: list) -> None:
    def report(got: int) -> bool:
        done.append(got)
        return got < 300

    with pytest.raises(model_download.DownloadStopped):
        await model_download.download_model(_MODEL, report)


async def _download() -> None:
    await model_download.download_model(_MODEL, lambda _got: True)


@pytest.mark.asyncio
async def test_a_stopped_download_continues_where_it_was(hub):
    await _stop_in_the_weights([])
    kept = _part("model.safetensors").stat().st_size
    assert 0 < kept < len(_WEIGHTS)
    assert not _final("model.safetensors").exists() and not _final("config.json").exists()
    hub.asked.clear()
    await _download()
    assert hub.asked == [("model.safetensors", f"bytes={kept}-")]
    assert await asyncio.to_thread(_final("model.safetensors").read_bytes) == _WEIGHTS
    assert not _part("model.safetensors").exists()


@pytest.mark.asyncio
async def test_an_ignored_range_starts_the_file_again(hub):
    await _stop_in_the_weights([])
    hub.honour_range = False
    await _download()
    assert await asyncio.to_thread(_final("model.safetensors").read_bytes) == _WEIGHTS


@pytest.mark.asyncio
async def test_a_changed_file_starts_again(hub):
    await _stop_in_the_weights([])
    await asyncio.to_thread(_part("model.safetensors").write_bytes, b"x" * 100)  # what the old file had
    hub.etag, hub.asked = '"two"', []
    await _download()
    assert await asyncio.to_thread(_final("model.safetensors").read_bytes) == _WEIGHTS


@pytest.mark.asyncio
async def test_a_wrong_checksum_is_named_and_nothing_becomes_visible(hub):
    hub.content["model.safetensors"] = b"x" * len(_WEIGHTS)
    with pytest.raises(model_download.DownloadError) as failed:
        await _download()
    assert failed.value.code == model_download.CHECKSUM
    assert not _final("config.json").exists() and not _part("model.safetensors").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fault", "code"),
    [(aiohttp.ClientConnectionError(), "no_network"), (OSError(errno.ENOSPC, "full"), "disk_full")],
)
async def test_a_failure_is_named(hub, fault, code):
    hub.fail = fault
    with pytest.raises(model_download.DownloadError) as failed:
        await _download()
    assert failed.value.code == code


@pytest.mark.asyncio
async def test_a_disk_that_fills_up_keeps_what_arrived(hub, monkeypatch):
    seen = []

    def reserve(_directory, upcoming):
        seen.append(upcoming)
        if len(seen) > 3:
            raise disk_reserve.DiskReserveError("full")

    monkeypatch.setattr(model_download, "require_disk_reserve", reserve)
    with pytest.raises(model_download.DownloadError) as failed:
        await _download()
    assert failed.value.code == model_download.DISK_FULL
    assert _part("model.safetensors").stat().st_size > 0


@pytest.mark.asyncio
async def test_a_stopped_download_continues_through_a_redirect(hub):
    hub.redirected = True
    await _stop_in_the_weights([])
    hub.hops.clear()
    await _download()
    assert [headers.get("Range", "")[:6] for headers in hub.hops] == ["bytes="]
    assert await asyncio.to_thread(_final("model.safetensors").read_bytes) == _WEIGHTS


@pytest.mark.asyncio
async def test_a_stop_during_verification_publishes_nothing(hub, monkeypatch):
    asked = []
    check = model_download.file_matches_pin

    def verify(path, pinned):
        if path == _part("model.safetensors"):
            asked.append(True)  # the person presses stop while the weights are being hashed
        return check(path, pinned)

    monkeypatch.setattr(model_download, "file_matches_pin", verify)
    with pytest.raises(model_download.DownloadStopped):
        await model_download.download_model(_MODEL, lambda _got: not asked)
    assert not _final("model.safetensors").exists() and not _final("config.json").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(("why", "code"), [(socket.gaierror(), "no_network"), (None, "blocked_address")])
async def test_a_refused_address_is_not_called_a_network_fault(hub, why, code):
    cause = ValueError("refused")
    cause.__cause__ = why
    hub.fail = SSRFError("refused")
    hub.fail.__cause__ = cause
    with pytest.raises(model_download.DownloadError) as failed:
        await _download()
    assert failed.value.code == code


@pytest.mark.asyncio
async def test_a_stop_that_arrives_last_publishes_nothing(hub):
    async def stop_asked() -> bool:
        return True

    with pytest.raises(model_download.DownloadStopped):
        await model_download.download_model(_MODEL, lambda _got: True, stop_asked)

    assert not _final("model.safetensors").exists() and _part("model.safetensors").exists()


@pytest.mark.asyncio
async def test_the_files_are_published_off_the_event_loop(hub, monkeypatch):
    seen: list[int] = []
    publish = model_download._publish

    def recorded(ready):
        seen.append(threading.get_ident())
        publish(ready)

    monkeypatch.setattr(model_download, "_publish", recorded)
    await _download()

    assert seen and threading.get_ident() not in seen
