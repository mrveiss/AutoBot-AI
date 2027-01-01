# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the image and audio embedding models are handed: decoded media, or a refusal (#24529)."""

from __future__ import annotations

import asyncio
import io
from typing import Any

import numpy as np

from media.audio.decode import decoded_audio, refuse_low_rate
from media.audio.long_upload import is_long_upload
from media.core.pipeline import decode_base64_media

#: The whole answer to content that cannot be embedded; the reason stays in the log.
REFUSED_MEDIA_TEXT = (
    "The content cannot be embedded: it cannot be read, its type is not supported, "
    "or it is audio outside the supported sample rate and length"
)


class RefusedMediaError(ValueError):
    """The content is at fault, not the server."""

    def __init__(self) -> None:
        super().__init__(REFUSED_MEDIA_TEXT)


def _file_bytes(content: str | bytes | None) -> bytes:
    """The bytes of a file given as bytes or as base64 text."""
    if isinstance(content, str):
        return decode_base64_media(content)
    if isinstance(content, bytes) and content:
        return content
    raise ValueError("No media content")


def _open_rgb(data: bytes) -> Any:
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as image:
            return image.convert("RGB")
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:  # Pillow's words for a bad file
        raise ValueError("Unreadable image") from exc


async def embedding_image(content: Any) -> Any:
    """An RGB image from a file, decoded in a thread; an image already opened passes through."""
    if content is not None and not isinstance(content, (str, bytes)):
        return content
    try:
        return await asyncio.to_thread(_open_rgb, _file_bytes(content))
    except ValueError as exc:
        raise RefusedMediaError() from exc


async def embedding_samples(content: Any) -> np.ndarray:
    """Mono samples at the model's rate from an audio file of any supported container; arrays pass through.

    Refused outside the supported sample rate and length. ``MediaLimitError`` passes through.
    """
    if isinstance(content, np.ndarray):
        return content
    try:
        data = _file_bytes(content)
        refuse_low_rate(data)
        if not await is_long_upload(data):
            async with decoded_audio(data) as audio:
                if not isinstance(audio, str) and len(audio):  # a path: longer than a clip
                    return audio
    except ValueError as exc:
        raise RefusedMediaError() from exc
    raise RefusedMediaError()
