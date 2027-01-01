# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""WAV arithmetic shared by every service that measures audio (#13841).

Two call sites computed ``getnframes() / float(framerate)`` independently
(`services/tts_client.py`, now `services/tts_throughput.py`, and
`voice_processing/providers/generic_provider.py`) and there was no audio module to
put it in, which is how it got duplicated.

TAKES AN OPEN HANDLE, deliberately, rather than bytes or a path. The two callers
differ in everything except the arithmetic: one is handed WAV **bytes** from a
streaming worker and must never raise, because telemetry cannot be allowed to
break audio delivery; the other opens a **path** and needs `readframes` and
`getframerate` off the same handle to build an `AudioInput`. A helper taking
bytes would force the second to open the file twice; one taking a path would
not serve the first at all. The shared thing is the arithmetic over an already
open file, so that is where the seam goes — each caller keeps its own input
type and its own error policy.

``scale_wav_volume`` is the exception: it transforms rather than measures, so it takes and returns WAV bytes,
the form the TTS worker's reply arrives in (#17783).
"""

from __future__ import annotations

import array
import io
import sys
import wave

#: Signed 16-bit sample range; scaled samples are clamped to it rather than wrapping.
_PCM16_MIN, _PCM16_MAX = -(2**15), 2**15 - 1


def wav_duration_seconds(wav: wave.Wave_read, *, file_bytes: int | None = None) -> float:
    """Playable length of an open WAV, or ``0.0`` when the header cannot say.

    A zero or negative frame rate is a malformed header rather than a
    zero-length file, and dividing by it would raise inside a caller that is
    usually measuring something incidental. Returning 0.0 keeps that decision
    here instead of at each call site.

    With *file_bytes*, the frames counted are at most what a file of that size can hold: a header may claim
    any number (a streamed WAV carries a placeholder), and a caller sizing a wait by it needs the real one (#23121).
    """
    frame_rate = wav.getframerate()
    if frame_rate <= 0:
        return 0.0
    frames = wav.getnframes()
    if file_bytes is not None:
        frames = min(frames, file_bytes // max(1, wav.getnchannels() * wav.getsampwidth()))
    return frames / float(frame_rate)


def scale_wav_volume(data: bytes, volume: float) -> bytes:
    """*data* (16-bit PCM WAV) with every sample multiplied by *volume*, clamped to the 16-bit range (#17783).

    ``volume`` is the linear gain the offline engine's ``volume`` property takes (0.0 silent, 1.0 unchanged), so
    worker audio honours the same setting. Raises ``ValueError`` for any other sample width: the TTS worker
    writes PCM_16, so another width is a contract break, not something to pass through unscaled.
    """
    with wave.open(io.BytesIO(data), "rb") as src:
        params = src.getparams()
        frames = src.readframes(src.getnframes())
    if params.sampwidth != 2:
        raise ValueError(f"volume scaling needs 16-bit PCM, got a {params.sampwidth * 8}-bit WAV")
    samples = array.array("h", frames)
    if sys.byteorder == "big":
        samples.byteswap()
    samples = array.array("h", (max(_PCM16_MIN, min(_PCM16_MAX, round(x * volume))) for x in samples))
    if sys.byteorder == "big":
        samples.byteswap()
    out = io.BytesIO()
    with wave.open(out, "wb") as dst:
        dst.setparams(params)
        dst.writeframes(samples.tobytes())
    return out.getvalue()
