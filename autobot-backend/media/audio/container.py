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
import re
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
#: The formats an ID3v2 tag is put in front of.
_TAG_CARRIERS = (".mp3", ".flac")
_FAMILIES = {".mp4": "mp4", ".m4a": "mp4", ".mov": "mp4", ".webm": "matroska", ".mkv": "matroska"}
_HEAD_BYTES = 16
#: How far into a file two MPEG audio frames in a row are looked for.
_FRAME_WINDOW = 256 * 1024
#: Frame headers tried inside that window, so a file full of them costs no more than any other.
_MAX_CANDIDATES = 4096
#: A sync byte that can start a header: 0xFF padding is passed over, as FF FF starts no layer II or III frame.
_SYNC = re.compile(rb"\xff(?=[\xe0-\xfe])")
#: kbit/s by (MPEG version 1 or not, layer): the index is the header's bit rate field, less one.
_BITRATES = {
    (True, 2): (32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (True, 1): (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (False, 2): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
    (False, 1): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}
#: Sample rates by the header's version field (3: MPEG-1, 2: MPEG-2, 0: MPEG-2.5).
_SAMPLE_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


class ContainerMismatchError(ValueError):
    """A file's content is not the type its name says. ``claimed`` and ``content`` name the two types, or are ""."""

    code = "upload.content_mismatch"

    def __init__(self, message: str, claimed: str = "", content: str = "") -> None:
        super().__init__(message)
        self.claimed, self.content = claimed, content


def refusal_message(claimed: str, content: str) -> str:
    """What a person is told about a file that is not the type its name says; either type may be ""."""
    said = f"is named as {claimed}" if claimed else "was offered as audio"
    return f"The file {said}, but its content is {content or 'not a known audio or video container'}."


def family(suffix: str) -> str:
    return _FAMILIES.get(suffix, suffix)


def _frame_length(header: bytes) -> int:
    """Bytes of the MPEG layer II or III frame *header* starts, 0 when it is no such header. AAC has no layer."""
    if len(header) < 4 or header[0] != 0xFF or header[1] & 0xE0 != 0xE0:
        return 0
    version, layer = (header[1] >> 3) & 3, (header[1] >> 1) & 3
    rate, index = (header[2] >> 2) & 3, header[2] >> 4
    if version == 1 or layer not in (1, 2) or rate == 3 or index in (0, 15):
        return 0
    samples_per_bit = 72 if layer == 1 and version != 3 else 144
    bitrate = _BITRATES[(version == 3, layer)][index - 1] * 1000
    return samples_per_bit * bitrate // _SAMPLE_RATES[version][rate] + ((header[2] >> 1) & 1)


def _two_frames(window: bytes) -> bool:
    """Two consecutive frames of one stream anywhere in *window*: junk rarely holds that by chance."""
    tried = 0
    for sync in _SYNC.finditer(window):
        start = sync.start()
        length = _frame_length(window[start : start + 4])
        if not length:
            continue
        following = window[start + length : start + length + 4]
        # the next frame has to be of the same stream: same version, layer and sample rate
        same = following[1:2] == window[start + 1 : start + 2] and _frame_length(following)
        if same and following[2] & 0x0C == window[start + 2] & 0x0C:
            return True
        tried += 1
        if tried == _MAX_CANDIDATES:
            break
    return False


def _at_start(head: bytes) -> str | None:
    if head[:4] in _RIFF_IDS and head[8:12] in _RIFF_FORMS:
        return _RIFF_FORMS[head[8:12]]
    for magic, offset, suffix in _SIGNATURES:
        if head[offset : offset + len(magic)] == magic:
            return suffix
    # one layer III header: how an MP3 without a tag starts (a layer II file is found by its frames)
    return ".mp3" if (_frame_length(head) and (head[1] >> 1) & 3 == 1) else None


def _tag_length(head: bytes) -> int:
    """Bytes the ID3v2 tag at the start of *head* occupies: header, synchsafe size, optional footer."""
    size = 0
    for byte in head[6:10]:
        size = (size << 7) | (byte & 0x7F)
    return 10 + size + (10 if head[5] & 0x10 else 0)


def _behind_tag(source: BinaryIO, head: bytes) -> str | None:
    """What follows an ID3v2 tag: MP3 or FLAC, else None, also for a tag that runs past the end."""
    if len(head) < 10:
        return None
    source.seek(_tag_length(head))
    window = source.read(_FRAME_WINDOW)
    found = _at_start(window[:_HEAD_BYTES])
    if found in _TAG_CARRIERS:
        return found
    if window.lstrip(b"\x00").startswith(b"fLaC"):  # padding between the tag and the stream
        return ".flac"
    return ".mp3" if _two_frames(window) else None


def claimed_extension(filename: str) -> str:
    """The allowed extension *filename* claims to be, "" when it claims none."""
    own = os.path.splitext(filename)[1].lower()
    return own if own in SecurityConstants.ALLOWED_AUDIO_EXTENSIONS else ""


def identify(source: BinaryIO, claimed: str = "", *, lenient: bool = False) -> str | None:
    """The suffix of the container *source* holds, or None. Reads a few bytes, at most a bounded window.

    *claimed*: the file's name. An MP3 it names may start with junk, a foreign tag or mid-frame, so its frames are
    looked for. *lenient*: for audio already accepted, or when only its start is at hand, a tag with nothing
    recognisable behind it is taken for what such a tag is put in front of.
    """
    head = source.read(_HEAD_BYTES)
    if head[:3] == b"ID3":
        found = _behind_tag(source, head)
        if found or not lenient:
            return found
        return ".flac" if claimed_extension(claimed) == ".flac" else ".mp3"
    found = _at_start(head)
    if found is None and claimed_extension(claimed) == ".mp3":
        source.seek(0)
        return ".mp3" if _two_frames(source.read(_FRAME_WINDOW)) else None
    return found


def identify_bytes(data: bytes, claimed: str = "", *, lenient: bool = False) -> str | None:
    return identify(io.BytesIO(data), claimed, lenient=lenient)


def identify_file(path: str | os.PathLike, claimed: str = "", *, lenient: bool = False) -> str | None:
    """:func:`identify` for the file at *path*. BLOCKING.

    None means the content is no known container. A file that cannot be read raises ``OSError``: it is not judged.
    """
    with open(path, "rb") as fh:
        return identify(fh, claimed, lenient=lenient)


def video_only_suffix(data: bytes) -> str | None:
    return next((suffix for magic, suffix in _VIDEO_ONLY if data[: len(magic)] == magic), None)


def require_content_matches(found: str | None, filename: str) -> None:
    """Raise :class:`ContainerMismatchError` unless *found* is an allowed container that fits *filename*.

    A name without an allowed extension claims nothing, so only the content is judged.
    """
    claimed = claimed_extension(filename)
    fits = found in SecurityConstants.ALLOWED_AUDIO_EXTENSIONS and (not claimed or family(claimed) == family(found))
    if fits:
        return
    named, content = claimed.lstrip(".").upper(), found.lstrip(".").upper() if found else ""
    raise ContainerMismatchError(refusal_message(named, content), named, content)


def require_file_matches(path: str | os.PathLike, filename: str, hint: str = "") -> None:
    """:func:`require_content_matches` for the file at *path*. BLOCKING.

    *hint*: a name that helps to read the content but claims nothing, such as a remote server's.
    """
    require_content_matches(identify_file(path, hint or filename), filename)


def require_bytes_match(data: bytes, filename: str, hint: str = "") -> None:
    require_content_matches(identify_bytes(data, hint or filename), filename)
