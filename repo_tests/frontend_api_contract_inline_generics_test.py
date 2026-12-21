# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Inline-generic counting in the frontend API-contract ratchet reads code, not prose (#15771, #17377).

Split out of ``frontend_api_contract_ratchet_test`` to keep that module under the line ceiling.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from repo_tests.frontend_api_contract_ratchet_test import _measure


@pytest.mark.parametrize(
    ("label", "name", "source", "expected"),
    [
        ("code", "a.ts", "const r = api.get<Shape>('/x')\n", 1),
        ("line comment quoting it", "a.ts", "// was api.get<Shape>('/x'), now derived\n", 0),
        ("block comment quoting it", "a.ts", "/* api.get<Shape>('/x') */\nconst a = 1\n", 0),
        ("code beside a comment", "a.ts", "// api.get<A>()\nconst r = api.post<B>('/y')\n", 1),
        ("trailing comment after code", "a.ts", "const a = 1 // was api.get<Shape>('/x')\n", 0),
        ("code and a trailing comment", "a.ts", "const r = api.get<A>('/x') // not api.get<B>('/y')\n", 1),
        ("generic only inside a string literal", "a.ts", "const s = \"api.get<Shape>('/x')\"\n", 1),
        ("slashes inside a string are not a comment", "a.ts", "const u = 'http://h'; api.get<Shape>('/x')\n", 1),
        (
            "vue script block",
            "a.vue",
            "<script setup lang=\"ts\">\nconst r = api.get<Shape>('/x') // note\n</script>\n",
            1,
        ),
        ("vue template html comment", "a.vue", "<template><!-- was api.get<Shape>('/x') --></template>\n", 0),
        (
            "vue html comment beside script call",
            "a.vue",
            "<template><!-- api.get<A>('/x') --></template>\n<script setup lang=\"ts\">\nconst r = api.get<B>('/y')\n</script>\n",
            1,
        ),
    ],
)
def test_the_inline_generic_count_reads_code_and_not_prose(
    tmp_path: Path, label: str, name: str, source: str, expected: int
) -> None:
    """#15771: documenting a removal must not keep the removed construct counted; strings stay counted."""
    assert _measured(tmp_path, {name: source}) == expected, label


def _measured(repo: Path, files: dict[str, str]) -> int:
    """`inline_generics` as the ratchet itself measures an app tree holding *files* (the real wiring)."""
    src = repo / "app" / "src"
    src.mkdir(parents=True, exist_ok=True)
    for name, source in files.items():
        (src / name).write_text(source, encoding="utf-8")
    return _measure("app", repo, frozenset())["inline_generics"]


_CONTRACT = "import type { components } from '@/types/generated/api'\n"


def test_the_ratchet_counts_an_inline_shape_and_not_one_traced_to_the_contract(tmp_path: Path) -> None:
    """#18798, through the ratchet's own measurement: both sides of the detector reach the count."""
    traced = _CONTRACT + "const r = api.get<components['schemas']['X']>('/x')\n"
    inline = _CONTRACT + "const r = api.get<{ a: string }>('/x')\n"
    assert _measured(tmp_path / "traced", {"a.ts": traced}) == 0
    assert _measured(tmp_path / "inline", {"a.ts": inline}) == 1
