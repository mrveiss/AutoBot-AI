# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every judge degradation code has a sentence in the workflow builder, and no other code does (#24512)."""

from __future__ import annotations

import re

from repo_tests._paths import repo_root

_BACKEND_CODES = repo_root() / "autobot-backend" / "judges" / "__init__.py"
_FRONTEND_TABLE = repo_root() / "autobot-frontend" / "src" / "composables" / "useWorkflowSocketNotices.ts"


def backend_codes(source: str) -> set[str]:
    """Values of the module's ``DEGRADATION_*`` constants."""
    return set(re.findall(r'^DEGRADATION_\w+(?:[ \t]*:[^=\n]+)?[ \t]*=[ \t]*["\']([^"\']+)["\']', source, re.MULTILINE))


def frontend_codes(source: str) -> set[str]:
    """Keys of the ``JUDGE_DEGRADATION_KEYS`` table."""
    table = re.search(r"JUDGE_DEGRADATION_KEYS = \{(.*?)\} as const", source, re.DOTALL)
    return set(re.findall(r"^\s*(\w+):", table.group(1), re.MULTILINE)) if table else set()


def test_the_detectors_read_what_they_name() -> None:
    assert backend_codes('DEGRADATION_A = "a_b"\nOTHER = "c"\n') == {"a_b"}
    assert backend_codes('DEGRADATION_B: Final[str] = "c_d"\n') == {"c_d"}
    assert frontend_codes("const JUDGE_DEGRADATION_KEYS = {\n  a_b: 'x.y',\n} as const;") == {"a_b"}
    assert frontend_codes("const OTHER = {\n  a_b: 'x.y',\n} as const;") == set()


def test_the_builder_has_a_sentence_for_exactly_the_backends_codes() -> None:
    backend = backend_codes(_BACKEND_CODES.read_text(encoding="utf-8"))
    assert backend, "no DEGRADATION_* constant found; the codes moved"
    assert frontend_codes(_FRONTEND_TABLE.read_text(encoding="utf-8")) == backend
