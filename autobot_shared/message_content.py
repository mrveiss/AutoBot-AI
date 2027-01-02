# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a chat message's ``content`` holds: plain text, or a list of text and image parts.

The canonical request carries an image as an OpenAI-style ``image_url`` part with a data URL. Each provider turns that
part into its own wire format beside its message formatting; everything that only measures, compresses, caches or logs
a message reads it through this module, so an image counts as one fixed estimate and its bytes never reach a log.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, Tuple

from autobot_shared.env_utils import env_int

#: Tokens one image counts as in every estimate, whatever its size. A screenshot costs a vision model roughly this;
#: the length of its base64 text says nothing about the cost.
IMAGE_TOKEN_ESTIMATE = env_int("CHAT_VISION_IMAGE_TOKEN_ESTIMATE", default=1100)

#: The same cost for an estimator that divides a character count by four.
_IMAGE_CHARS = IMAGE_TOKEN_ESTIMATE * 4

#: The canonical part, and the block the Anthropic API takes as it is.
_IMAGE_PART_TYPES = ("image_url", "image")

#: What stands for an image wherever a message is logged, traced or kept.
IMAGE_OMITTED = "[image omitted]"


def image_part(image_b64: str, media_type: str = "image/png") -> Dict[str, Any]:
    """The canonical content part for one base64-encoded image."""
    return {"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{image_b64}", "detail": "high"}}


def image_data(part: Dict[str, Any]) -> Tuple[str, str]:
    """``(media type, base64 text)`` of an image part; ``ValueError`` when the image is not embedded in it."""
    source = part.get("source") or {}
    if source.get("data"):  # the Anthropic block
        return source.get("media_type") or "image/png", source["data"]
    url = str((part.get("image_url") or {}).get("url") or "")
    header, separator, data = url.partition(";base64,")
    if not separator or not header.startswith("data:image/"):
        raise ValueError("An image must be embedded in the message as a base64 data URL.")
    return header[len("data:") :], data


def is_image_part(part: Any) -> bool:
    """Whether one content part is an image."""
    return isinstance(part, dict) and part.get("type") in _IMAGE_PART_TYPES


def content_text(content: Any) -> str:
    """The text of a ``content`` value: joined part-list, plain string, or ``""``.

    Anything that is neither (``None``, ``0``, ``False``, a stray dict) resolves to ``""`` rather than being
    ``str()``-ed, which would put the literal ``"False"`` in front of the model.

    ``isinstance(part.get("text"), str)`` is load-bearing, not defensive: a part with ``text: None`` is a shape
    providers genuinely emit, and it 500'd the live chat path once (#14065).
    """
    if isinstance(content, list):
        return " ".join(
            part["text"]
            for part in content
            if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
        ).strip()
    return content if isinstance(content, str) else ""


def _images_in(content: Any) -> int:
    return sum(map(is_image_part, content)) if isinstance(content, list) else 0


def content_chars(content: Any) -> int:
    """The length of a ``content`` value for a characters-per-token estimate; an image counts as its fixed cost."""
    return len(content_text(content)) + _images_in(content) * _IMAGE_CHARS


def image_count(messages: Iterable[Any]) -> int:
    """How many images *messages* carry, as content parts or in a message's own ``images`` list."""
    carried = (message for message in messages if isinstance(message, dict))
    return sum(_images_in(message.get("content")) + len(message.get("images") or ()) for message in carried)


def image_tokens(messages: Iterable[Any]) -> int:
    """The fixed token estimate of every image in *messages*."""
    return image_count(messages) * IMAGE_TOKEN_ESTIMATE


def image_chars(messages: Iterable[Any]) -> int:
    """:func:`image_tokens` as characters, for a payload size."""
    return image_count(messages) * _IMAGE_CHARS


def _without_images(message: Any) -> Any:
    if not isinstance(message, dict):
        return message
    kept = {name: value for name, value in message.items() if name != "images"}
    if isinstance(kept.get("content"), list):
        omitted = {"type": "text", "text": IMAGE_OMITTED}
        kept["content"] = [omitted if is_image_part(part) else part for part in kept["content"]]
    return kept


def messages_without_images(messages: Any) -> Any:
    """*messages* for a log, a trace or a stored record: each image replaced by a marker, the rest unchanged."""
    return [_without_images(message) for message in messages] if isinstance(messages, list) else messages
