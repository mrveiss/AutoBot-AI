# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one definition of "is a prompt file" (#16121).

The prompt loader, its change detection and cache key, and the HTTP API that lists the prompt tree all ask
:func:`is_prompt_file`, so the loaded set and the served set are the same set. There is no second rule to keep in
step: the extension set and the hidden-or-private name rule live here and nowhere else.
"""

from __future__ import annotations

from pathlib import Path

#: Plain-text prompt files (Issue #380).
TEXT_PROMPT_EXTENSIONS = frozenset({".md", ".txt", ".prompt"})
#: YAML-sectioned prompt files (Issue #4484).
YAML_PROMPT_EXTENSIONS = frozenset({".yml", ".yaml"})
PROMPT_FILE_EXTENSIONS = TEXT_PROMPT_EXTENSIONS | YAML_PROMPT_EXTENSIONS
#: A name starting with one of these is hidden or profile metadata (``_context.md``), not a prompt.
NON_PROMPT_NAME_PREFIXES = (".", "_")


def is_prompt_file(name: str) -> bool:
    """True when *name* (a file name, not a path) is a prompt file: an accepted extension, not hidden or private."""
    return Path(name).suffix in PROMPT_FILE_EXTENSIONS and not name.startswith(NON_PROMPT_NAME_PREFIXES)
