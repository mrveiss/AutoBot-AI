# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which media container a file really is, from its own bytes (#17993). The one table of signatures.

Upload checks, the decoder's demuxer pin and the video pipeline all read it: a second table drifts.
A container is named by a suffix; the names one demuxer reads alike form a family.
"""

from __future__ import annotations

import io
import os
from typing import BinaryIO

from autobot_shared.ssot_constants import SecurityConstants

#: ``(magic, offset, suffix)``. The atoms after ``ftyp`` start a QuickTime file that has no ``ftyp``.
_SIGNATURES = (
    (b"\x1a\x45\xdf\xa3", 0, ".webm"),
    (b"OggS", 0, ".ogg"),
    (b"fLaC", 0, ".flac"),
    (b"ftyp", 4, ".m4a"),
    (b"moov", 4, ".mov"),
    (b"mdat", 4, ".mov"),
    (b"wide", 4, ".mov"),
    (b"free", 4, ".mov"),
    (b"skip", 4, ".mov"),
)
#: RIFF form type at offset 8 -> suffix. RF64 and BW64 are the 64-bit spellings of a WAV.
_RIFF_FORMS = {b"WAVE": ".wav", b"AVI ": ".avi"}
_RIFF_IDS = (b"RIFF", b"RF64", b"BW64")
#: Looser signatures that only the video pipeline accepts: too weak to admit an upload on.
_VIDEO_ONLY = ((b"RIFF", ".avi"), (b"\x1fG\xef\xff", ".ts"), (b"\x47", ".ts"))
#: An ID3v2 tag whose payload matches nothing: an MP3 with padding, or a FLAC the tag hides.
TAGGED = ".id3"
_TAG_CARRIERS = frozenset({".mp3", ".flac"})
_FAMILIES = {".mp4": "mp4", ".m4a": "mp4", ".mov": "mp4", ".webm": "matroska", ".mkv": "matroska"}
_HEAD_BYTES = 16


class ContainerMismatchError(ValueError):
    """A file's content is not the type its name says. The message names both."""

    code = "upload.content_mismatch"


def family(suffix: str) -> str:
    return _FAMILIES.get(suffix, suffix)


def _mpeg_audio_frame(head: bytes) -> bool:
    """An MPEG layer III frame header: how an MP3 without a tag starts. AAC's header has no layer."""
    if len(head) < 3 or head[0] != 0xFF or head[1] & 0xE0 != 0xE0:
        return False
    version, layer = (head[1] >> 3) & 3, (head[1] >> 1) & 3
    return version != 1 and layer == 1 and head[2] >> 4 != 0xF and (head[2] >> 2) & 3 != 3


def _at_start(head: bytes) -> str | None:
    if head[:4] in _RIFF_IDS and head[8:12] in _RIFF_FORMS:
        return _RIFF_FORMS[head[8:12]]
    for magic, offset, suffix in _SIGNATURES:
        if head[offset : offset + len(magic)] == magic:
            return suffix
    return ".mp3" if _mpeg_audio_frame(head) else None


def _tag_length(head: bytes) -> int:
    """Bytes the ID3v2 tag at the start of *head* occupies: header, synchsafe size, optional footer."""
    size = 0
    for byte in head[6:10]:
        size = (size << 7) | (byte & 0x7F)
    return 10 + size + (10 if head[5] & 0x10 else 0)


def identify(source: BinaryIO) -> str | None:
    """The suffix of the container *source* holds, :data:`TAGGED`, or None. Reads two small pieces."""
    head = source.read(_HEAD_BYTES)
    if head[:3] != b"ID3":
        return _at_start(head)
    if len(head) < 10:
        return TAGGED
    source.seek(_tag_length(head))
    inner = source.read(_HEAD_BYTES)
    if not inner:  # only the start of the file is at hand
        return TAGGED
    return _at_start(inner) or TAGGED


def identify_bytes(data: bytes) -> str | None:
    return identify(io.BytesIO(data))


def identify_file(path: str | os.PathLike) -> str | None:
    """:func:`identify` for the file at *path*; None also when it cannot be read. BLOCKING."""
    try:
        with open(path, "rb") as fh:
            return identify(fh)
    except OSError:
        return None


def video_only_suffix(data: bytes) -> str | None:
    return next((suffix for magic, suffix in _VIDEO_ONLY if data[: len(magic)] == magic), None)


def require_content_matches(found: str | None, filename: str) -> None:
    """Raise :class:`ContainerMismatchError` unless *found* is an allowed container that fits *filename*.

    A name without an allowed extension claims nothing, so only the content is judged.
    """
    allowed = SecurityConstants.ALLOWED_AUDIO_EXTENSIONS
    own = os.path.splitext(filename)[1].lower()
    claimed = own if own in allowed else ""
    if found == TAGGED:
        fits = not claimed or claimed in _TAG_CARRIERS
    else:
        fits = found in allowed and (not claimed or family(claimed) == family(found))
    if fits:
        return
    content = found.lstrip(".").upper() if found else "not a known audio or video container"
    named = f"is named as {claimed.lstrip('.').upper()}" if claimed else "was offered as audio"
    raise ContainerMismatchError(f"The file {named}, but its content is {content}.")


def require_file_matches(path: str | os.PathLike, filename: str) -> None:
    """:func:`require_content_matches` for the file at *path*. BLOCKING."""
    require_content_matches(identify_file(path), filename)


def require_bytes_match(data: bytes, filename: str) -> None:
    require_content_matches(identify_bytes(data), filename)
