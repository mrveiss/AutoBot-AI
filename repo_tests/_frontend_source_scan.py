# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The two patterns the frontend source ratchets share (#22998).

Four ratchets (`frontend_local_formatter_ratchet_19680`, `frontend_local_date_formatter_ratchet_19905`,
`frontend_hand_built_relative_time_19606`, `kit_loading_ratchet_19906`) each carried their own copy of the
whole-line comment pattern, and three (those two formatter ratchets and `frontend_hand_rolled_file_save_ratchet_20770`)
a copy of the test-file path pattern. One definition here, so a fix to either reaches every scanner.

The comment pattern drops WHOLE-LINE comments only, which is what these ratchets' pinned counts were measured
against. The ratchets that need trailing or block comments handled use `tools.lint._comment_syntax`; this module
is on the pending-migration list in `_comment_regex_pending` until the formatter ratchets move there too.
"""

from __future__ import annotations

import re

#: Path fragments that mark a test, spec or story file (matched as a substring of the repo-relative path).
TEST_FILE_FRAGMENTS = r"\.test\.|\.spec\.|\.stories\.|/__tests__/"

#: A test, spec or story file's path.
TEST_FILE_PATH = re.compile(rf"({TEST_FILE_FRAGMENTS})")

#: A whole line that is a `//` comment, a `*` block-comment continuation or a `/*` opener.
COMMENT_LINE = re.compile(r"^[ \t]*(?://|\*|/\*).*$", re.M)


def drop_comment_lines(text: str) -> str:
    """*text* with every whole-line comment removed (trailing comments are kept)."""
    return COMMENT_LINE.sub("", text)
