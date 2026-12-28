# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The ARIA outline ``aria_snapshot()`` returns, parsed into nodes (#23711)."""

import pytest

from services.web_pipeline.aria_outline import AriaOutlineError, parse_aria_outline
from services.web_pipeline.snapshot import AccessibilitySnapshot

# Shaped as Playwright renders it: quoted name, quoted key, attributes, text, /url.
OUTLINE = r"""- banner:
  - heading "Say \"hi\"" [level=1]
  - list:
    - listitem:
      - link "Home":
        - /url: /home
    - 'listitem "Note: read"': "first: line\nsecond"
- text: Plain words
- checkbox "Accept" [checked] [disabled]
- textbox "Email": user@example.com"""


def _shape(node):
    return (node.role, node.name, [_shape(child) for child in node.children])


def test_roles_names_and_nesting():
    root = parse_aria_outline(OUTLINE, name="Page")

    link = ("link", "Home", [])
    note = ("listitem", "Note: read", [("text", "first: line\nsecond", [])])
    items = ("list", "", [("listitem", "", [link]), note])
    assert _shape(root) == (
        "WebArea",
        "Page",
        [
            ("banner", "", [("heading", 'Say "hi"', []), items]),
            ("text", "Plain words", []),
            ("checkbox", "Accept", []),
            ("textbox", "Email", []),
        ],
    )


def test_attributes_properties_and_values():
    banner, _, checkbox, textbox = parse_aria_outline(OUTLINE).children
    heading, items = banner.children

    assert heading.level == 1
    assert items.children[0].children[0].properties == {"url": "/home"}
    assert (checkbox.checked, checkbox.disabled) == (True, True)
    assert (textbox.value, textbox.children) == ("user@example.com", [])


def test_required_flag_and_a_value_beside_a_placeholder():
    outline = "\n".join(
        [
            '- textbox "Email" [required]:',
            "  - /placeholder: you@example.com",
            "  - text: bob@example.com",
            '- combobox "Colour":',
            '  - option "Red"',
        ]
    )

    textbox, combobox = parse_aria_outline(outline).children

    assert (textbox.required, textbox.value, textbox.children) == (True, "bob@example.com", [])
    assert textbox.properties == {"placeholder": "you@example.com"}
    assert (combobox.value, _shape(combobox)) == (None, ("combobox", "Colour", [("option", "Red", [])]))


def test_to_text_of_the_parsed_tree():
    text = AccessibilitySnapshot().to_text(parse_aria_outline(OUTLINE, name="Page"))

    assert text == "\n".join(
        [
            'WebArea "Page"',
            "  banner",
            '    heading "Say "hi""',
            "    list",
            "      listitem",
            '        link "Home"',
            '      listitem "Note: read"',
            '        text "first: line\nsecond"',
            '  text "Plain words"',
            '  checkbox "Accept" checked=True disabled',
            "  textbox \"Email\" value='user@example.com'",
        ]
    )


@pytest.mark.parametrize(
    "outline",
    [
        "button",
        '- button "unterminated',
        "- list:\n      - listitem",
        "- /url: /orphan",
        '- paragraph: "unterminated',
        "- heading [level=one]",
    ],
)
def test_an_unreadable_line_is_an_error_not_a_partial_tree(outline):
    with pytest.raises(AriaOutlineError):
        parse_aria_outline(outline)
