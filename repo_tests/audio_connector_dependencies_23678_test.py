# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The audio connector imports no third-party package the backend install does not declare (#19863)."""

from __future__ import annotations

import ast
import re
import sys

from repo_tests._paths import repo_root

_ROOT = repo_root()
_CONNECTOR = _ROOT / "autobot-backend" / "knowledge" / "connectors" / "audio_connector.py"
_REQUIREMENTS = _ROOT / "autobot-backend" / "requirements.txt"
_FIRST_PARTY = frozenset({"autobot_shared", "knowledge", "media", "voice_processing"})
_DISTRIBUTIONS = {"yt_dlp": "yt-dlp"}


def _third_party_imports(source: str) -> set[str]:
    roots = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level:
            roots.add((node.module or "").split(".")[0])
    return roots - _FIRST_PARTY - set(sys.stdlib_module_names)


def _declared() -> set[str]:
    lines = _REQUIREMENTS.read_text(encoding="utf-8").splitlines()
    return {m.group(0).lower() for line in lines if (m := re.match(r"[A-Za-z0-9][A-Za-z0-9_.-]*", line.strip()))}


def test_every_third_party_import_of_the_connector_is_declared() -> None:
    imports = _third_party_imports(_CONNECTOR.read_text(encoding="utf-8"))
    assert imports, "the scan found no third-party import at all"
    assert sorted(name for name in imports if _DISTRIBUTIONS.get(name, name).lower() not in _declared()) == []


def test_contrast_an_undeclared_import_is_reported() -> None:
    assert _third_party_imports("def f():\n    import whisper") - _declared() == {"whisper"}
