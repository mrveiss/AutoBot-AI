# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``mask_code_regions``: CommonMark-like and independent of text that arrives later (#23257).

The delta stream cleans a reply piece by piece; that is exact only if what is code in a piece never depends on
the text after it. These tests pin the rules that make it so.
"""

import random

import pytest

from chat_workflow.thought_markers import mask_code_regions, scan_code_regions, unwrap_invented_tags

TAG = "[XX]a[/XX]"


def _blanked(text: str, start: int, end: int) -> str:
    return text[:start] + " " * (end - start) + text[end:]


@pytest.mark.parametrize("opener", ["```", "~~~", "````", "``` python", "  ```"])
def test_an_unclosed_fence_masks_from_its_opener_to_the_end(opener):
    text = f"lead\n{opener}\n{TAG}\nmore"
    assert mask_code_regions(text) == _blanked(text, len("lead\n"), len(text))
    assert unwrap_invented_tags(text) == text


def test_a_fence_closes_only_on_a_line_of_its_own_character_at_least_as_long():
    for body in ("~~~\n", "``\n", "``` x\n", "x ```\n"):
        text = f"```\n{body}{TAG}"
        assert unwrap_invented_tags(text) == text, body  # still inside the fence
    assert unwrap_invented_tags(f"````\n```\n{TAG}") == f"````\n```\n{TAG}"
    assert unwrap_invented_tags(f"```\nx\n```\n{TAG}") == "```\nx\n```\na"
    assert unwrap_invented_tags(f"~~~~\nx\n~~~~~ \n{TAG}") == "~~~~\nx\n~~~~~ \na"


def test_a_fence_opens_only_at_the_start_of_a_line():
    assert mask_code_regions("see ~~~ and ~~~ here") == "see ~~~ and ~~~ here"
    assert mask_code_regions(f"x ```y``` {TAG}")[-len(TAG) :] == TAG  # an inline span, not a fence to the end
    assert mask_code_regions("x ```y``` z") == "x " + " " * 7 + " z"


def test_a_backtick_fence_info_string_cannot_hold_a_backtick():
    text = f"```a``` {TAG}"
    assert unwrap_invented_tags(text) == "```a``` a"  # an inline span, the tag after it is prose


@pytest.mark.parametrize("text", ["a `b\nc` d", "a ``b\nc`` d", "a `b", "a ``b", "it's a `stray word"])
def test_an_unclosed_inline_opener_is_literal_and_never_crosses_a_line(text):
    assert mask_code_regions(text) == text


def test_a_stray_backtick_hides_nothing_after_it():
    text = f"it's a `stray\n{TAG}"
    assert unwrap_invented_tags(text) == "it's a `stray\na"


def test_an_inline_span_closes_at_the_next_run_of_exactly_its_width():
    assert mask_code_regions("`a`` b` c") == " " * 7 + " c"
    assert mask_code_regions("``a ` b`` c") == " " * 9 + " c"
    assert mask_code_regions("`a` `b`") == " " * 7


def test_length_is_always_preserved():
    for text in ("```", "``` x\n`y", "a\r\n~~~\r\nb", "`", "", "é`é`é"):
        assert len(mask_code_regions(text)) == len(text)


def test_scan_reports_the_fence_still_open_and_resumes_from_one():
    masked, fence = scan_code_regions("a\n````\nx\n")
    assert fence == "````" and masked == "a\n" + " " * 7
    assert scan_code_regions("```\nb\n", fence="```")[1] is None  # closed
    assert scan_code_regions("x\n", fence="```") == (" " * 2, "```")


def test_the_mask_of_a_finished_line_never_depends_on_later_text():
    rng = random.Random(23257)
    atoms = ["`", "``", "```", "~~~", "x ", "\n", "\n", " ", "[XX]a[/XX]", "é", "~~~~\n", "```py\n"]
    for _ in range(3000):
        text = "".join(rng.choice(atoms) for _ in range(rng.randint(1, 16)))
        full = mask_code_regions(text)
        for end in (i + 1 for i, ch in enumerate(text) if ch == "\n"):
            assert mask_code_regions(text[:end]) == full[:end], (text, end)
