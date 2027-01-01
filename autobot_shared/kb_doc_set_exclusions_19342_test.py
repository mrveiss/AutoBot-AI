# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The one exclusion list leaves out what only the indexer used to leave out (#19342)."""

import pytest

from autobot_shared.kb_doc_set import EXCLUDE_PATTERNS, in_doc_set, should_exclude_file


@pytest.mark.parametrize(
    "path",
    [
        "docs/guide_old.md",
        "docs/guide_backup.md",
        "docs/archives/old.md",
        "docs/reports/finished/done.md",
        "docs/changelog/a.md",
        "docs/feature-records/a.md",
        "docs/developer/_index.md",
    ],
)
def test_the_set_leaves_out(path: str) -> None:
    assert not in_doc_set(path)


@pytest.mark.parametrize("path", ["docs/guide.tmp", "docs/guide.bak", "logs/debug.log"])
def test_the_populate_script_leaves_out(path: str) -> None:
    assert should_exclude_file(f"/{path}", EXCLUDE_PATTERNS)


def test_an_ordinary_document_is_kept() -> None:
    assert in_doc_set("docs/features/authentication.md")
