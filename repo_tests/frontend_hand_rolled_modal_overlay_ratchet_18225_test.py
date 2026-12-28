# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A dialog is the kit's `BaseModal` / `BaseDrawer`, not a screen-sized overlay of its own (#18225).

**The boundary.** The count is `.vue` files under `autobot-frontend/src` and `autobot-slm-frontend/src`
(tests, specs and stories excluded) that spell a full-screen overlay by hand: the `fixed inset-0`
utility pair, a `modal-overlay` / `modal-backdrop` / `dialog-overlay` class, or `position: fixed` with
`inset: 0`. Whole-line comments are dropped. The kit (`libs/autobot-ui`) holds the one implementation
and is not scanned.

**What the pin holds.** 16 files that still carry an overlay in those spellings and wait for their own change: the chat frame's mobile sidebar scrim, the canvas context-menu backdrop, the mobile nav scrim, the SLM fullscreen Grafana frame, and a dozen panels and views not yet sorted into modal, lightbox or full-screen surface. The pin is down-only against the base (#19283); the reach floor guards the scan itself.

**Every overlay.** A file count misses a second overlay in a listed file, so `KNOWN` lists how many each `.vue` file has. A new one fails; a file that loses one lowers its entry. Counted: each tag (attributes may run over several lines) whose `class` / `:class` holds `fixed` with `inset-0` or all four full-edge utilities, or one of the three class names, or whose `style` / `:style` is fixed and covers the screen; and each `<style>` rule that is fixed and covers the screen, by `position: fixed` or `@apply`. Covering is `inset: 0`, or `top: 0` and `left: 0` with a right/width and a bottom/height that are 0 or 100%, vw or vh.

**Not counted:** classes put together in `<script>`, a second use of a class that a style rule of the file already covers, global stylesheets (`.css`), `.ts` files, `inset` spellings other than zero (`inset: 0px 0px` counts, `calc()` does not), and `position: sticky` or `absolute`.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from repo_tests._frontend_source_scan import TEST_FILE_PATH, drop_comment_lines
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import (
    BaseHasNoTable,
    base_table,
    keys_added_over_base,
    raised_known_entries,
)
from repo_tests._reach import declare

_ROOTS = ("autobot-frontend/src", "autobot-slm-frontend/src")
_OVERLAY = re.compile(
    r"fixed\s+inset-0"
    r"|(?<![\w-])(?:modal-overlay|modal-backdrop|dialog-overlay)"
    r"|position:\s*fixed\s*;\s*inset:\s*0"
)

PIN = 16

_NAMED = re.compile(r"(?<![\w-])(?:modal-overlay|modal-backdrop|dialog-overlay)(?![\w-])")
_BLOCKS = re.compile(r"<(script|style)\b[^>]*>(.*?)</\1>", re.S)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
_ATTRIBUTE = r"""[^\s"'<>=/]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'<>`]+))?"""
_TAG = re.compile(rf"<[A-Za-z][\w.-]*(?:\s+{_ATTRIBUTE}|\s*/)*\s*>")
_CLASS_VALUE = re.compile(r"""(?<![\w-])class\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_STYLE_VALUE = re.compile(r"""(?<![\w-])style\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_RULE_BODY = re.compile(r"\{([^{}]*)\}")
_APPLY = re.compile(r"@apply\s+([^;}]+)")
_TOKEN_BREAK = re.compile(r"[\s\"'{}\[\],`]+")
_EDGES = (("top-0",), ("left-0",), ("right-0", "w-full", "w-screen"), ("bottom-0", "h-full", "h-screen"))
_ZERO = r"""\s*:\s*['"]?0(?:px)?(?![\w.%])"""
_FULL = r"""\s*:\s*['"]?100(?:%|[dsl]?v[hw])"""
_CSS_EDGES = (
    rf"top{_ZERO}",
    rf"left{_ZERO}",
    rf"(?:right{_ZERO}|width{_FULL})",
    rf"(?:bottom{_ZERO}|height{_FULL})",
)
_FIXED = re.compile(r"""position\s*:\s*['"]?fixed""")

KNOWN: dict[str, int] = {
    "autobot-frontend/src/components/analytics/AgentCostPanel.vue": 1,
    "autobot-frontend/src/components/analytics/SourceManager.vue": 1,
    "autobot-frontend/src/components/artifact-cells/ImageCell.vue": 1,
    "autobot-frontend/src/components/charts/FunctionCallGraph.vue": 1,
    "autobot-frontend/src/components/charts/ImportTreeChart.vue": 1,
    "autobot-frontend/src/components/chat/ChatInterface.vue": 1,
    "autobot-frontend/src/components/chat/MCPPromptTemplatePicker.vue": 1,
    "autobot-frontend/src/components/chat/VoiceConversationOverlay.vue": 1,
    "autobot-frontend/src/components/desktop/DesktopInterface.vue": 2,
    "autobot-frontend/src/components/knowledge/KnowledgeGraph.vue": 1,
    "autobot-frontend/src/components/knowledge/KnowledgePersistenceDialog.vue": 2,
    "autobot-frontend/src/components/layout/AppHeader.vue": 1,
    "autobot-frontend/src/components/settings/VoiceSettingsPanel.vue": 2,
    "autobot-frontend/src/components/vision/GUIAutomationControls.vue": 1,
    "autobot-frontend/src/components/vision/MediaGallery.vue": 2,
    "autobot-frontend/src/components/vision/ScreenCaptureViewer.vue": 1,
    "autobot-frontend/src/components/workflow/WorkflowCanvas.vue": 1,
    "autobot-frontend/src/views/AnalyticsView.vue": 1,
    "autobot-frontend/src/views/AuditLogsView.vue": 1,
    "autobot-frontend/src/views/BusinessIntelligenceView.vue": 1,
    "autobot-frontend/src/views/llc/HeartbeatMonitor.vue": 1,
    "autobot-slm-frontend/src/components/monitoring/GrafanaDashboard.vue": 1,
    "autobot-slm-frontend/src/views/monitoring/GrafanaDashboards.vue": 1,
}


def _utilities_cover(text: str) -> bool:
    tokens = set(_TOKEN_BREAK.split(text))
    if "fixed" not in tokens:
        return False
    return "inset-0" in tokens or all(tokens.intersection(edge) for edge in _EDGES)


def _edges_cover(declared: str) -> bool:
    if re.search(rf"(?<![\w-])inset{_ZERO}", declared):
        return True
    return all(re.search(rf"(?<![\w-]){edge}", declared) for edge in _CSS_EDGES)


def _rule_covers(body: str) -> bool:
    applied = " ".join(_APPLY.findall(body))
    fixed = _FIXED.search(body) or "fixed" in applied.split()
    return _utilities_cover(applied) or bool(fixed) and _edges_cover(body)


def _values(pattern: re.Pattern[str], tag: str) -> str:
    return " ".join(double or single for double, single in pattern.findall(tag))


def _tag_covers(tag: str) -> bool:
    classes, style = _values(_CLASS_VALUE, tag), _values(_STYLE_VALUE, tag)
    if _NAMED.search(classes) or _utilities_cover(classes):
        return True
    return bool(_FIXED.search(style)) and _edges_cover(style)


def overlays(source: str) -> int:
    """How many overlays *source* draws by hand, comments removed."""
    text = drop_comment_lines(_HTML_COMMENT.sub("", source))
    markup = _BLOCKS.sub("", text)
    styles = " ".join(body for kind, body in _BLOCKS.findall(text) if kind == "style")
    tags = sum(1 for tag in _TAG.findall(markup) if _tag_covers(tag))
    return tags + sum(1 for body in _RULE_BODY.findall(styles) if _rule_covers(body))


def _sources(root: Path) -> list[Path]:
    found = []
    for rel in _ROOTS:
        src = root / rel
        for path in sorted(src.rglob("*.vue")):
            inner = "/" + path.relative_to(src).as_posix()
            if "node_modules" not in path.parts and not TEST_FILE_PATH.search(inner):
                found.append(path)
    return found


def _population(root: Path) -> list[str]:
    return [p.relative_to(root).as_posix() for p in _sources(root)]


REACH = declare(
    "frontend-hand-rolled-modal-overlay-scan",
    discover=_population,
    what="vue sources in both frontends",
    roots=_ROOTS,
)


def count(paths: list[Path]) -> int:
    """Files in *paths* that spell a full-screen overlay by hand, comment lines removed."""
    return sum(1 for p in paths if _OVERLAY.search(drop_comment_lines(p.read_text(encoding="utf-8"))))


def counted(root: Path, paths: list[str]) -> dict[str, int]:
    found = {rel: overlays((root / rel).read_text(encoding="utf-8")) for rel in paths}
    return {rel: number for rel, number in found.items() if number}


def _w(root: Path, rel: str, body: str) -> Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    return target


class TestTheDetectorWorksBeforeItsOutputIsRead:
    def test_each_hand_rolled_spelling_counts_once_per_file(self, tmp_path: Path) -> None:
        paths = [
            _w(tmp_path, "a/A.vue", '<div class="fixed inset-0 z-50 bg-black/50">x</div>\n'),
            _w(tmp_path, "a/B.vue", '<div class="modal-overlay"></div>\n<div class="modal-overlay"></div>\n'),
            _w(tmp_path, "a/C.vue", "<style>.x { position: fixed; inset: 0; }</style>\n"),
            _w(tmp_path, "a/D.vue", ".dialog-overlay { color: red }\n"),
        ]
        assert count(paths) == 4

    def test_a_kit_modal_and_a_comment_are_not_overlays(self, tmp_path: Path) -> None:
        paths = [
            _w(tmp_path, "a/E.vue", '<BaseModal v-model="open" title="x" />\n'),
            _w(tmp_path, "a/F.vue", "// fixed inset-0 was here\n"),
        ]
        assert count(paths) == 0

    @pytest.mark.parametrize(
        "source",
        [
            '<div class="bg-black fixed z-50 inset-0">x</div>',
            "<div :class=\"{ 'fixed inset-0': open }\">x</div>",
            '<div class="fixed top-0 left-0 h-full w-full">x</div>',
            "<style>.a {\n  inset: 0;\n  color: red;\n  position: fixed;\n}</style>",
            "<style>.a { position: fixed; top: 0; right: 0; bottom: 0; left: 0; }</style>",
            "<style>.a { @apply fixed inset-0 z-50; }</style>",
            '<div class="modal-backdrop">x</div>',
            '<div\n  v-if="open"\n  class="bg-black fixed"\n  :class="{ \'inset-0\': full }"\n>x</div>',
            '<div style="position: fixed; inset: 0; z-index: 9">x</div>',
            "<div\n  :style=\"{ position: 'fixed', top: 0, left: 0, width: '100vw', height: '100vh' }\"\n>x</div>",
            "<style>.a { position: fixed; top: 0; left: 0; width: 100%; height: 100dvh; }</style>",
        ],
    )
    def test_every_spelling_of_an_overlay_is_counted(self, source: str) -> None:
        assert overlays(source) == 1

    def test_two_overlays_in_one_file_count_twice(self) -> None:
        assert overlays('<div class="fixed inset-0"></div>\n<div class="fixed inset-0"></div>') == 2

    @pytest.mark.parametrize(
        "source",
        [
            '<div class="fixed bottom-4 right-4">toast</div>',
            '<div class="absolute inset-0">inside its parent</div>',
            '<div class="fixed top-0 left-0 h-full w-64">side panel</div>',
            "<style>.a { position: absolute; inset: 0; }</style>",
            "<style>.modal-overlay-title { color: red; }</style>",
            "<style>.a { position: fixed; top: 0; left: 0; width: 100px; height: 100px; }</style>",
            "<style>.a { position: fixed; top: 0.5rem; left: 0; width: 100%; height: 100%; }</style>",
            '<!-- <div class="fixed inset-0"> -->',
        ],
    )
    def test_what_does_not_cover_the_screen_is_not_counted(self, source: str) -> None:
        assert overlays(source) == 0


def test_no_file_draws_more_overlays_than_listed() -> None:
    root = repo_root()
    now = counted(root, REACH.examined(root))
    assert now == KNOWN, "A new overlay uses BaseModal / BaseDrawer from @autobot/ui; a removed one lowers KNOWN."


def test_no_overlay_entry_was_added_or_raised_against_the_base() -> None:
    rel = "repo_tests/frontend_hand_rolled_modal_overlay_ratchet_18225_test.py"
    # A base without the table is it being introduced; one with it, even emptied, freezes it.
    assert not keys_added_over_base(repo_root(), rel, "KNOWN", KNOWN), "KNOWN only loses files"
    try:
        base = base_table(repo_root(), (rel,), "KNOWN")
    except BaseHasNoTable:
        return
    assert not raised_known_entries(KNOWN, base), "KNOWN only goes down"


def test_the_apps_do_not_hand_roll_more_modal_overlays_than_pinned() -> None:
    root = repo_root()
    for rel in _ROOTS:
        assert (root / rel).is_dir(), f"{rel} has moved; this guard reads it by path"
    now = count([root / rel for rel in REACH.examined(root)])
    assert now <= PIN, f"{now} hand-rolled overlays, pin {PIN}: use BaseModal / BaseDrawer from @autobot/ui."
    assert now == PIN, f"{now} hand-rolled overlays, pin says {PIN}: lower PIN to {now} (#18225)."


def test_the_pin_was_not_raised_against_the_base() -> None:
    base = base_table(repo_root(), ("repo_tests/frontend_hand_rolled_modal_overlay_ratchet_18225_test.py",), "PIN")
    if base != {}:
        assert PIN <= base, f"PIN rose from {base} to {PIN}; the pin only goes down."
