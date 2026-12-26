# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#21045: Company OS notices are wired into the layout; the parallel transport is gone."""

import re

import pytest
from repo_tests._paths import repo_root

from tools.lint._comment_syntax import code_text, strip_html_comments

# What this guard reads, declared for scoping (#22586): only the frontend trees.
SUBJECTS = ("frontend",)

ROOT = repo_root()
FRONTEND = ROOT / "autobot-frontend" / "src"


_IMPORT = re.compile(
    r"^import \{[^}]*\buseLlcCompanyNotices\b[^}]*\} from ['\"]@/composables/useLlcCompanyNotices['\"]", re.M
)
_CALL = re.compile(r"^\s*useLlcCompanyNotices\(\s*\w", re.M)


def _wires_notices(vue_source: str) -> bool:
    """The component imports the composable and calls it, in code and not in a comment (#21338)."""
    code = strip_html_comments(code_text(vue_source, name="Layout.vue"))
    return bool(_IMPORT.search(code) and _CALL.search(code))


def test_layout_uses_the_notices_composable():
    layout = (FRONTEND / "views" / "llc" / "LlcCompanyLayout.vue").read_text(encoding="utf-8")
    assert _wires_notices(layout)


_IMPORT_LINE = "import { useLlcCompanyNotices } from '@/composables/useLlcCompanyNotices'"
_CALL_LINE = "useLlcCompanyNotices(routeCompanyId)"


def _component(*lines: str) -> str:
    return "\n".join(['<script setup lang="ts">', *lines, "</script>", "<template><div /></template>", ""])


def test_contrast_an_import_and_a_call_count_as_wired():
    assert _wires_notices(_component(_IMPORT_LINE, _CALL_LINE))
    assert _wires_notices(_component(_IMPORT_LINE, "useLlcCompanyNotices(", "  routeCompanyId,", ")"))


@pytest.mark.parametrize(
    "source",
    [
        _component(_IMPORT_LINE),
        _component(_CALL_LINE),
        _component(f"// {_IMPORT_LINE}", f"// {_CALL_LINE}"),
        _component(_IMPORT_LINE, f"// {_CALL_LINE}"),
        _component("/*", _IMPORT_LINE, _CALL_LINE, "*/"),
        f"<!--\n{_IMPORT_LINE}\n{_CALL_LINE}\n-->\n" + _component(),
    ],
    ids=["no call", "no import", "line comments", "call commented out", "block comment", "html comment"],
)
def test_contrast_a_missing_or_commented_line_is_not_wired(source):
    assert not _wires_notices(source)


def test_unused_parallel_transport_removed():
    assert not (FRONTEND / "composables" / "useLLCNotifications.ts").exists()
