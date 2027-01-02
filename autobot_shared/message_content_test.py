# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An image in a message counts as one fixed cost, and its bytes leave no trace outside the provider's request."""

from __future__ import annotations

import pytest

from autobot_shared import message_content as mc

_B64 = "iVBORw0=" * 500
_PARTS = [{"type": "text", "text": "what is this?"}, mc.image_part(_B64)]
_MESSAGES = [{"role": "system", "content": "Be brief."}, {"role": "user", "content": _PARTS}]


def test_the_canonical_part_is_an_embedded_image_and_reads_back() -> None:
    part = mc.image_part(_B64, "image/jpeg")
    assert part["type"] == "image_url"
    assert part["image_url"]["url"] == f"data:image/jpeg;base64,{_B64}"
    assert mc.image_data(part) == ("image/jpeg", _B64)


def test_an_anthropic_image_block_reads_the_same_way() -> None:
    block = {"type": "image", "source": {"type": "base64", "media_type": "image/webp", "data": _B64}}
    assert mc.is_image_part(block)
    assert mc.image_data(block) == ("image/webp", _B64)


@pytest.mark.parametrize("url", ["https://pictures.example.test/a.png", "data:text/plain;base64,aGk=", ""])
def test_an_image_that_is_not_embedded_is_refused(url: str) -> None:
    with pytest.raises(ValueError, match="embedded"):
        mc.image_data({"type": "image_url", "image_url": {"url": url}})


@pytest.mark.parametrize(
    ("content", "text"),
    [("plain ", "plain "), (_PARTS, "what is this?"), (None, ""), (False, ""), ([{"type": "text", "text": None}], "")],
)
def test_content_text_reads_every_shape_of_content(content, text: str) -> None:
    assert mc.content_text(content) == text


def test_an_image_counts_as_the_same_cost_whatever_its_size() -> None:
    small, large = (mc.content_chars([mc.image_part(data)]) for data in ("aGk=", _B64))
    assert small == large == mc.IMAGE_TOKEN_ESTIMATE * 4
    assert mc.content_chars("four") == 4


def test_images_are_counted_as_parts_and_in_a_messages_own_list() -> None:
    assert mc.image_count(_MESSAGES) == 1
    assert mc.image_count([{"role": "user", "content": "look", "images": [_B64, _B64]}]) == 2
    assert mc.image_count([{"role": "user", "content": "no image"}]) == 0
    assert mc.image_tokens(_MESSAGES) == mc.IMAGE_TOKEN_ESTIMATE


def test_messages_without_images_keep_everything_else_and_leave_the_original_alone() -> None:
    kept = mc.messages_without_images([*_MESSAGES, {"role": "user", "content": "b", "images": [_B64]}])
    assert _B64 not in repr(kept)
    assert kept[0] == _MESSAGES[0]
    assert kept[1]["content"] == [_PARTS[0], {"type": "text", "text": mc.IMAGE_OMITTED}]
    assert kept[2] == {"role": "user", "content": "b"}
    assert mc.image_count(_MESSAGES) == 1
