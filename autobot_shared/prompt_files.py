# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one definition of "is a prompt file" (#16121).

The prompt loader, its change detection and cache key, and the HTTP API that lists the prompt tree all read these
sets, so the loaded set and the served set cannot diverge.
"""

from __future__ import annotations

from pathlib import Path

#: Plain-text prompt files (Issue #380).
TEXT_PROMPT_EXTENSIONS = frozenset({".md", ".txt", ".prompt"})
#: YAML-sectioned prompt files (Issue #4484).
YAML_PROMPT_EXTENSIONS = frozenset({".yml", ".yaml"})
PROMPT_FILE_EXTENSIONS = TEXT_PROMPT_EXTENSIONS | YAML_PROMPT_EXTENSIONS


def is_prompt_file(name: str) -> bool:
    """True when *name* has an extension the prompt tree accepts."""
    return Path(name).suffix in PROMPT_FILE_EXTENSIONS
