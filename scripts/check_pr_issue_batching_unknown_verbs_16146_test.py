# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A reference the batching check does not count is named to its author (#16146).

The three texts are the first versions of three real pull request bodies, taken from their edit history. The check
counted none of the references and advised adding a rationale, so each author reworded something that was right.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_pr_issue_batching import check, referenced_issues, uncounted_references  # noqa: E402

_REAL = {
    "#16099": ("Enables #15495, #15496.\n", ["Enables #15495, #15496"]),
    "#16103": (
        "Contributes to #16089 \u2014 **does not close it alone.** See the correction below.\n",
        ["Contributes to #16089"],
    ),
    "#16127": (
        "Closes #16126. Completes #15953's two outstanding acceptance criteria.\n\n## Batch rationale\n\nOne file.\n",
        ["Completes #15953"],
    ),
}


@pytest.mark.parametrize("pr", sorted(_REAL))
def test_the_message_quotes_what_was_not_counted(pr: str) -> None:
    body, expected = _REAL[pr]
    assert uncounted_references(body) == expected
    ok, message = check(body)
    assert ok and message.startswith("::warning::")
    for text in expected:
        assert f"`{text}`" in message, message
    assert "closes/fixes/resolves" in message and "refs/references/part of" in message


@pytest.mark.parametrize(
    "body",
    [
        "Closes #1\nRefs #2\n",
        "Closes #1, #2\n",
        "Refs #7. Completes #7 in part.\n",  # counted under the first keyword already
        "Closes #1. The cause is described in #22 and #23.\n",  # a number inside a sentence is prose
        "Closes #1\n\n`Enables #9`\n",  # an example, not a reference
    ],
)
def test_a_counted_or_incidental_number_is_not_reported(body: str) -> None:
    assert uncounted_references(body) == []
    assert "Not counted" not in check(body)[1]


@pytest.mark.parametrize("second", ["Enables #2", "**Enables #2**", "_Enables #2_"])
def test_a_second_sentence_may_carry_emphasis(second: str) -> None:
    assert uncounted_references(f"Closes #1. {second}.\n") == ["Enables #2"]


def test_a_verb_nobody_listed_is_named_as_well() -> None:
    """The vocabulary is not widened: an unknown verb still links nothing, and any of them is quoted."""
    body = "Closes #1\n- **Unblocks: #44**\n"
    assert referenced_issues(body) == {"1"}
    assert uncounted_references(body) == ["Unblocks: #44"]
