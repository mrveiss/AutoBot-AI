# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The shared WAV helpers: duration (#13841) and volume scaling (#17783)."""

import array
import io
import sys
import wave

import pytest

from autobot_shared.audio_wav import scale_wav_volume, wav_duration_seconds


def _wav(*, frames: int, rate: int) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate if rate > 0 else 8000)
        out.writeframes(b"\x00\x00" * frames)
    payload = bytearray(buffer.getvalue())
    if rate <= 0:
        # Patch the sample-rate field directly: `wave` refuses to WRITE a bad
        # rate, and a malformed header is exactly the case the guard exists for.
        payload[24:28] = rate.to_bytes(4, "little", signed=True) if rate >= 0 else (0).to_bytes(4, "little")
    return bytes(payload)


def test_duration_is_frames_over_rate() -> None:
    with wave.open(io.BytesIO(_wav(frames=16000, rate=16000)), "rb") as wav:
        assert wav_duration_seconds(wav) == 1.0


def test_a_fractional_duration_is_not_rounded() -> None:
    """Throughput sums many short chunks; rounding each one would drift the total."""
    with wave.open(io.BytesIO(_wav(frames=8000, rate=16000)), "rb") as wav:
        assert wav_duration_seconds(wav) == 0.5


def test_an_empty_payload_is_zero_not_an_error() -> None:
    with wave.open(io.BytesIO(_wav(frames=0, rate=16000)), "rb") as wav:
        assert wav_duration_seconds(wav) == 0.0


def test_a_zero_frame_rate_returns_zero_rather_than_raising() -> None:
    """The guard's whole purpose: a malformed header must not raise into a caller
    that is measuring something incidental to its real job."""
    with wave.open(io.BytesIO(_wav(frames=1000, rate=0)), "rb") as wav:
        assert wav_duration_seconds(wav) == 0.0


def test_a_header_cannot_claim_more_frames_than_the_file_holds() -> None:
    payload = bytearray(_wav(frames=16000, rate=16000))
    payload[40:44] = (0xFFFFFFFE).to_bytes(4, "little")
    with wave.open(io.BytesIO(bytes(payload)), "rb") as wav:
        assert wav_duration_seconds(wav) > 100_000
        assert wav_duration_seconds(wav, file_bytes=len(payload)) == pytest.approx(1.0, abs=0.01)


def test_the_file_size_leaves_an_honest_header_alone() -> None:
    payload = _wav(frames=8000, rate=16000)
    with wave.open(io.BytesIO(payload), "rb") as wav:
        assert wav_duration_seconds(wav, file_bytes=len(payload)) == 0.5


def _pcm16(samples: list[int], *, width: int = 2) -> bytes:
    data = array.array("h", samples)
    if sys.byteorder == "big":
        data.byteswap()
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(width)
        out.setframerate(16000)
        out.writeframes(data.tobytes() if width == 2 else b"\x00" * len(samples) * width)
    return buffer.getvalue()


def _samples(wav_bytes: bytes) -> list[int]:
    with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
        data = array.array("h", wav.readframes(wav.getnframes()))
    if sys.byteorder == "big":
        data.byteswap()
    return list(data)


def test_volume_zero_silences_and_one_leaves_samples_unchanged() -> None:
    source = _pcm16([1000, -1000, 32767, -32768])
    assert _samples(scale_wav_volume(source, 0.0)) == [0, 0, 0, 0]
    assert _samples(scale_wav_volume(source, 1.0)) == [1000, -1000, 32767, -32768]


def test_volume_scales_linearly_and_clamps_instead_of_wrapping() -> None:
    source = _pcm16([1000, -1000, 30000, -30000])
    assert _samples(scale_wav_volume(source, 0.5)) == [500, -500, 15000, -15000]
    assert _samples(scale_wav_volume(source, 2.0)) == [2000, -2000, 32767, -32768]


def test_a_non_16_bit_wav_is_refused_not_passed_through() -> None:
    with pytest.raises(ValueError, match="16-bit"):
        scale_wav_volume(_pcm16([0, 0], width=1), 0.0)
