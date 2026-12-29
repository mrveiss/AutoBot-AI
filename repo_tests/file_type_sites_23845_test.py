# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every place that names the ``.docx`` extension asks the file type registry, or says why not (#23845).

``.docx`` is the witness: it was written out in eleven backend files. A new literal of it in backend or shared
code fails here until the file is listed. What it cannot see: another extension, the word ``docx`` without the
dot, the web app, and a set built at run time.
"""

from __future__ import annotations

import ast
from pathlib import Path

from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOTS = ("autobot-backend", "autobot_shared")

_SETTING = "a default a user's settings replace: which files to watch or sync, not how one is read"
_SAFETY = "storage and filename safety rules of the base; nothing is read"

#: ``{path: why it writes the literal}``.
REASONS: dict[str, str] = {
    "autobot-backend/file_readers/word/reader.py": "the reader's own declaration",
    "autobot-backend/file_type_claims.py": "what stays claimed when a declaration is lost; reads nothing",
    "autobot-backend/api/knowledge.py": "keeps the structured result of a PDF or Word upload; reads via registry",
    "autobot-backend/knowledge/connectors/gdrive.py": _SETTING + "; the dispatch asks the registry first",
    "autobot-backend/knowledge/connectors/onedrive.py": _SETTING + "; the dispatch asks the registry first",
    "autobot-backend/knowledge/connectors/file_server.py": "a plain-text reader's skip list, beside the registry",
    "autobot-backend/skills/builtin/document_analysis.py": "a narrower offer; the registry says if it may be read",
    "autobot-backend/api/files.py": _SAFETY,
    "autobot_shared/security/upload_filename_policy.py": _SAFETY,
    "autobot-backend/utils/file_categorization.py": "names files for code analysis; over the size ceiling",
    "autobot-backend/media/document/zip_formats.py": "content sniffing, which stays with the base",
}


def _production(root: Path) -> list[str]:
    """Tracked non-test python. An empty enumeration is REACH's to refuse, not an exception."""
    try:
        tracked = tracked_paths(root, *_ROOTS)
    except EmptyEnumeration:
        return []
    return [
        relative
        for relative in tracked
        if relative.endswith(".py") and not is_test_filename(relative) and "tests" not in relative.split("/")
    ]


REACH = declare(
    "file-type-sites-23845",
    discover=_production,
    what="non-test python source",
    roots=_ROOTS,
    growth=300,
    floor=4000,  # population 4083, window (3783, 4083); near the top, as the tree grows before it lands (#19676)
)


def writes_the_literal(source: str) -> bool:
    """Whether a string constant in *source* is exactly ``.docx``."""
    return any(isinstance(n, ast.Constant) and n.value == ".docx" for n in ast.walk(parse_cache.parse(source)))


def test_every_docx_literal_is_classified() -> None:
    root = repo_root()
    found = {
        relative
        for relative in REACH.examined(root)
        if ".docx" in (text := (root / relative).read_text(encoding="utf-8")) and writes_the_literal(text)
    }

    assert found - set(REASONS) == set(), "ask file_type_registry, or add the file with its reason"
    assert set(REASONS) - found == set(), "these no longer write the literal; drop them"


def test_a_planted_literal_is_seen() -> None:
    assert writes_the_literal("SUPPORTED = {'.docx'}\n")
    assert not writes_the_literal('"""Reads .docx files."""\n')
