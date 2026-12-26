# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one opener of a decoded WAV, plain RIFF or RF64 (#23731). All BLOCKING.

A RIFF header counts its data in 32 bits, so a decode over 4 GB is written as RF64, whose ``ds64`` chunk holds
64-bit sizes. The stdlib ``wave`` module refuses RF64. :func:`open_wav` answers a plain WAV with ``wave`` itself and
an RF64 one with :class:`Rf64Reader`, which offers the same reading calls and raises the same errors.
"""

from __future__ import annotations

import os
import struct
import wave
from typing import BinaryIO, NamedTuple

_RF64 = b"RF64"
#: ``fmt `` tags that hold integer PCM: plain, and extensible with the PCM subtype.
_PCM, _EXTENSIBLE = 1, 0xFFFE
#: What a 32-bit size field holds when the real size is in ``ds64``.
_IN_DS64 = 0xFFFFFFFF
#: How much of a chunk is read; the rest of it, and every other chunk, is skipped unread.
_READ_BYTES = {b"ds64": 24, b"fmt ": 26}


class WavParams(NamedTuple):
    """The fields, in order, of what ``wave.Wave_read.getparams`` answers; ``Wave_write.setparams`` takes it."""

    nchannels: int
    sampwidth: int
    framerate: int
    nframes: int
    comptype: str
    compname: str


def _exactly(stream: BinaryIO, count: int) -> bytes:
    data = stream.read(count)
    if len(data) < count:
        raise EOFError("the WAV header is cut off")
    return data


def _pcm_format(body: bytes) -> tuple[int, int, int]:
    """``(channels, rate, sample width)`` of a ``fmt `` chunk; ``wave.Error`` when it is not integer PCM."""
    if len(body) < 16:
        raise wave.Error("fmt chunk is too short")
    tag, channels, rate, _, _, bits = struct.unpack("<HHIIHH", body[:16])
    if tag == _EXTENSIBLE and len(body) >= 26:
        tag = struct.unpack("<H", body[24:26])[0]
    if tag != _PCM or not channels or not bits:
        raise wave.Error("only integer PCM is read")
    return channels, rate, (bits + 7) // 8


class Rf64Reader:
    """An RF64 file of integer PCM, read with the calls of ``wave.Wave_read``."""

    def __init__(self, stream: BinaryIO, owns_stream: bool) -> None:
        self._stream, self._owns = stream, owns_stream
        self._position = 0
        self._channels, self._rate, self._width, self._data_start, data_size = self._parse()
        available = self._stream.seek(0, os.SEEK_END) - self._data_start  # the header may state more than there is
        self._stream.seek(self._data_start)
        self._frames = max(0, min(data_size, available)) // (self._channels * self._width)

    def _parse(self) -> tuple[int, int, int, int, int]:
        """Walk the chunks up to the samples: ``(channels, rate, width, where they start, their size)``."""
        header = _exactly(self._stream, 12)
        if header[:4] != _RF64 or header[8:] != b"WAVE":
            raise wave.Error("not an RF64 WAVE file")
        data_size_64 = fmt = None
        while True:
            name, size = struct.unpack("<4sI", _exactly(self._stream, 8))
            if name == b"data":
                if fmt is None or (size == _IN_DS64 and data_size_64 is None):
                    raise wave.Error("data chunk before its description")
                return (*fmt, self._stream.tell(), data_size_64 if size == _IN_DS64 else size)
            body = _exactly(self._stream, min(size, _READ_BYTES.get(name, 0)))
            self._stream.seek(size + size % 2 - len(body), os.SEEK_CUR)
            if name == b"ds64" and size >= 24:
                data_size_64 = struct.unpack("<QQQ", body[:24])[1]
            elif name == b"fmt ":
                fmt = _pcm_format(body)

    def getnchannels(self) -> int:
        return self._channels

    def getsampwidth(self) -> int:
        return self._width

    def getframerate(self) -> int:
        return self._rate

    def getnframes(self) -> int:
        return self._frames

    def getparams(self) -> WavParams:
        return WavParams(self._channels, self._width, self._rate, self._frames, "NONE", "not compressed")

    def tell(self) -> int:
        return self._position

    def setpos(self, position: int) -> None:
        if not 0 <= position <= self._frames:
            raise wave.Error("position not in range")
        self._position = position
        self._stream.seek(self._data_start + position * self._channels * self._width)

    def readframes(self, count: int) -> bytes:
        """Up to *count* frames from the position; fewer where the file ends."""
        frame = self._channels * self._width
        data = self._stream.read(max(0, min(count, self._frames - self._position)) * frame)
        self._position += len(data) // frame
        return data

    def close(self) -> None:
        if self._owns:
            self._stream.close()

    def __enter__(self) -> "Rf64Reader":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def open_wav(source: str | os.PathLike[str] | BinaryIO) -> "wave.Wave_read | Rf64Reader":
    """*source* (a path, or a seekable binary stream) opened for reading; raises as ``wave.open`` does."""
    if not isinstance(source, (str, os.PathLike)):
        start = source.tell()
        magic = source.read(4)
        source.seek(start)
        return Rf64Reader(source, owns_stream=False) if magic == _RF64 else wave.open(source, "rb")
    stream = open(source, "rb")  # noqa: SIM115 - the reader returned closes it
    try:
        if stream.read(4) != _RF64:
            stream.close()
            return wave.open(os.fspath(source), "rb")
        stream.seek(0)
        return Rf64Reader(stream, owns_stream=True)
    except BaseException:
        stream.close()
        raise
