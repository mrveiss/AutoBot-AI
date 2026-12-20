# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""cliff.toml keeps `(#N)` issue references in the changelog (#23140).

The old strip rule was a TOML literal string that needed a literal backslash, so it never
matched. The owner chose to keep the references; this pins that no preprocessor removes one.
"""

import re
import tomllib
from pathlib import Path

CLIFF = Path(__file__).resolve().parent.parent / "cliff.toml"
SUBJECT = "fix(scope): something broken (#123)"


def _preprocessors():
    data = tomllib.loads(CLIFF.read_text(encoding="utf-8"))
    return data["git"]["commit_preprocessors"]


def test_no_preprocessor_strips_issue_reference():
    subject = SUBJECT
    for rule in _preprocessors():
        subject = re.sub(rule["pattern"], rule["replace"], subject)
    assert "(#123)" in subject
