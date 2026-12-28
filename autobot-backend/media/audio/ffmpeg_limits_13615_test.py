# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every uploaded container is read by a limited process; a bad one fails there and harms nothing (#13615)."""

import asyncio
import contextlib
import os
import shutil
import signal
import subprocess  # nosec B404  # builds the test's own input
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from media.audio import ffmpeg_limits, ffmpeg_service
from media.audio.disk_reserve import DecodingLimitError
from media.audio.ffmpeg_service import FFmpegService

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")


def _mkv(path) -> str:
    """Two seconds of a tone and a video track in one Matroska file."""
    command = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=2", "-f", "lavfi"]
    command += ["-i", "color=size=32x32:duration=2", "-c:v", "mpeg4", "-c:a", "pcm_s16le", "-y", str(path)]
    subprocess.run(command, check=True, timeout=60)  # nosec B603  # fixed argv, no shell
    return str(path)


def _garbage_mkv(path) -> str:
    """A file that starts as Matroska does and holds nothing else."""
    path.write_bytes(b"\x1a\x45\xdf\xa3" + os.urandom(4096))
    return str(path)


@pytest.fixture
def spawned(monkeypatch) -> list[list[str]]:
    """The argv of every child really started, in order."""
    seen: list[list[str]] = []
    spawn = asyncio.create_subprocess_exec

    async def record(*argv, **kwargs):
        seen.append(list(argv))
        return await spawn(*argv, **kwargs)

    monkeypatch.setattr(ffmpeg_limits.asyncio, "create_subprocess_exec", record)
    return seen


def _assert_confined(argv: list[str]) -> None:
    """Run what stood in front of the decoder again, around a program that reports its limits and interfaces."""
    at = next(index for index, part in enumerate(argv) if os.path.basename(part) == "ffmpeg")
    report = [*argv[:at], "cat", "/proc/self/limits", "/proc/self/net/dev"]
    if not os.path.exists("/proc/self/limits"):
        return
    # Fixed argv, no shell.
    out = subprocess.run(report, capture_output=True, text=True, check=True, timeout=30).stdout  # nosec B603
    if shutil.which("prlimit"):
        space = next(line for line in out.splitlines() if line.startswith("Max address space"))
        assert str(ffmpeg_limits.limits_for(0)["RLIMIT_AS"]) in space.split()
    if ffmpeg_limits._probe_network_prefix():
        assert [line.split(":")[0].strip() for line in out.splitlines() if "|" not in line and ":" in line] == ["lo"]


@needs_ffmpeg
@pytest.mark.asyncio
async def test_a_valid_mkv_yields_its_audio(tmp_path, spawned):
    out = await FFmpegService().extract_audio(_mkv(tmp_path / "talk.mkv"), str(tmp_path / "out.wav"))
    with wave.open(out, "rb") as decoded:
        assert decoded.getnframes() / decoded.getframerate() == pytest.approx(2.0, abs=0.1)
    _assert_confined(spawned[-1])


@needs_ffmpeg
@pytest.mark.asyncio
async def test_a_malformed_mkv_fails_and_the_next_file_still_decodes(tmp_path, spawned):
    broken = _garbage_mkv(tmp_path / "broken.mkv")
    service = FFmpegService()
    with pytest.raises(RuntimeError):
        await service.extract_audio(broken, str(tmp_path / "broken.wav"))
    assert not (tmp_path / "broken.wav").exists()
    assert await service.extract_audio(_mkv(tmp_path / "talk.mkv"), str(tmp_path / "out.wav"))
    _assert_confined(spawned[0])  # the child that read the broken file


@needs_ffmpeg
@pytest.mark.skipif(not hasattr(__import__("resource"), "prlimit"), reason="the limits need Linux")
@pytest.mark.asyncio
async def test_an_mkv_whose_output_passes_the_limit_is_stopped(tmp_path, monkeypatch):
    source = _mkv(tmp_path / "talk.mkv")
    monkeypatch.setenv("AUTOBOT_FFMPEG_OUTPUT_BYTES_BASE", "4096")
    monkeypatch.setenv("AUTOBOT_FFMPEG_OUTPUT_PER_INPUT_BYTE", "0")
    with pytest.raises(DecodingLimitError):
        await FFmpegService().extract_audio(source, str(tmp_path / "out.wav"))
    assert not (tmp_path / "out.wav").exists()


def test_cpu_and_output_limits_grow_with_the_input():
    small, large = ffmpeg_limits.limits_for(2**20), ffmpeg_limits.limits_for(2**34)
    assert large["RLIMIT_CPU"] > small["RLIMIT_CPU"] and large["RLIMIT_FSIZE"] > small["RLIMIT_FSIZE"]
    assert large["RLIMIT_AS"] == small["RLIMIT_AS"]


def test_a_setting_of_zero_leaves_that_limit_off(monkeypatch):
    for name in ("CPU_SECONDS_BASE", "MEMORY_MB", "OUTPUT_BYTES_BASE"):
        monkeypatch.setenv(f"AUTOBOT_FFMPEG_{name}", "0")
    assert ffmpeg_limits.limits_for(2**20) == {}


def test_the_command_takes_the_first_audio_stream_only(tmp_path):
    command = FFmpegService()._extract_command(str(tmp_path / "a.mkv"), "/out.wav", 16000, 1, None)
    assert command[command.index("-map") + 1] == "0:a:0" and "-vn" in command


def _spawned(monkeypatch, *, programs: tuple[str, ...], isolated: list[str]) -> dict:
    """Run one ``limited_process`` with the process spawn recorded instead of made."""
    seen: dict = {}

    async def spawn(*argv, **kwargs):
        seen.update(argv=list(argv), env=kwargs["env"], cwd=kwargs["cwd"], made=os.path.isdir(kwargs["cwd"]))
        return SimpleNamespace(pid=4242)

    monkeypatch.setattr(ffmpeg_limits.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(ffmpeg_limits.shutil, "which", lambda name: f"/bin/{name}" if name in programs else None)
    monkeypatch.setattr(ffmpeg_limits, "_network_prefix", isolated)
    return seen


async def _run(tmp_path) -> None:
    async with ffmpeg_limits.limited_process(["ffmpeg", "-version"], str(tmp_path / "in"), stdout=-1, stderr=-1):
        pass


@pytest.mark.asyncio
async def test_the_limits_and_the_isolation_are_in_the_command_and_the_work_directory_goes(tmp_path, monkeypatch):
    seen = _spawned(monkeypatch, programs=("prlimit",), isolated=["/bin/unshare", "--net", "--"])
    await _run(tmp_path)
    argv = seen["argv"]
    assert argv[:4] == ["/bin/unshare", "--net", "--", "/bin/prlimit"] and argv[-3:] == ["--", "ffmpeg", "-version"]
    assert {option.split("=")[0] for option in argv[4:-3]} == {"--core", "--cpu", "--as", "--fsize"}
    assert seen["made"] and not os.path.exists(seen["cwd"]) and seen["env"]["TMPDIR"] == seen["cwd"]


@pytest.mark.asyncio
async def test_without_the_prlimit_program_the_limits_are_set_after_the_start(tmp_path, monkeypatch):
    seen = _spawned(monkeypatch, programs=(), isolated=[])
    late = MagicMock()
    monkeypatch.setattr(ffmpeg_limits, "_limit_after_start", late)
    await _run(tmp_path)
    assert seen["argv"] == ["ffmpeg", "-version"]
    late.assert_called_once_with(4242, 0)


def test_a_host_that_refuses_a_new_namespace_gets_no_prefix(monkeypatch):
    monkeypatch.setattr(ffmpeg_limits.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(ffmpeg_limits.subprocess, "run", lambda *_a, **_k: SimpleNamespace(returncode=1))
    assert ffmpeg_limits._probe_network_prefix() == []


def test_the_probe_reads_with_the_demuxer_of_the_content(tmp_path):
    source = tmp_path / "talk.mp3"  # the name says one thing, the content another: the content decides
    source.write_bytes(b"OggS" + bytes(16))
    command = ffmpeg_service._probe_command(str(source), "-show_entries", "format=duration")
    assert command[command.index("-f") + 1] == "ogg"


@pytest.mark.asyncio
@pytest.mark.parametrize(("required", "refused"), [(True, True), (False, False)])
async def test_limits_that_cannot_be_set_refuse_the_file_where_they_are_required(
    tmp_path, monkeypatch, required, refused
):
    _spawned(monkeypatch, programs=(), isolated=[])
    reap = AsyncMock()
    monkeypatch.setattr(ffmpeg_limits, "_limit_after_start", lambda _pid, _size: False)
    monkeypatch.setattr(ffmpeg_limits, "kill_and_reap", reap)
    monkeypatch.setattr(ffmpeg_limits, "_LIMITS_REQUIRED", required)
    if refused:
        with pytest.raises(DecodingLimitError):
            await _run(tmp_path)
    else:
        await _run(tmp_path)
    assert reap.await_count == int(refused)


@pytest.fixture
def short_wav(tmp_path) -> str:
    """A file that starts as a WAV does; the tests that use it run no decoder."""
    path = tmp_path / "a.wav"
    path.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
    return str(path)


@pytest.mark.asyncio
@pytest.mark.parametrize("probe", ["header_duration", "packet_duration", "get_audio_duration"])
async def test_a_length_probe_ended_at_a_limit_says_so(short_wav, monkeypatch, probe):
    @contextlib.asynccontextmanager
    async def killed(*_args, **_kwargs):
        yield SimpleNamespace(returncode=-signal.SIGKILL)

    monkeypatch.setattr(ffmpeg_service, "limited_process", killed)
    monkeypatch.setattr(ffmpeg_service, "_communicate_bounded", AsyncMock(return_value=(b"", b"")))
    with pytest.raises(DecodingLimitError):
        await getattr(FFmpegService(), probe)(short_wav)


@pytest.mark.asyncio
@pytest.mark.parametrize("named", [False, True])
async def test_a_request_cancelled_before_the_decoder_starts_removes_only_its_own_file(
    tmp_path, short_wav, monkeypatch, named
):
    monkeypatch.setattr(ffmpeg_service.tempfile, "tempdir", str(tmp_path))
    kept = tmp_path / "earlier.wav"
    kept.touch()
    monkeypatch.setattr(ffmpeg_service.asyncio, "to_thread", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await FFmpegService().extract_audio(short_wav, str(kept) if named else None)
    assert {path.name for path in tmp_path.iterdir()} == {"a.wav", "earlier.wav"}
