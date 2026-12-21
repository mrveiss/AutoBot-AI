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

**What the pin holds.** 17 files that still carry an overlay and wait for their own change: the chat frame (an open PR owns it), the workflow canvas (at its size ceiling, needs a split), the command palette (a header-less palette the kit modal cannot yet host), the mobile nav scrim, the SLM fullscreen Grafana frame, and a dozen panels and views not yet sorted into modal, lightbox or full-screen surface. The pin is down-only against the base (#19283); the reach floor guards the scan itself.
"""

from __future__ import annotations

import re
from pathlib import Path

from repo_tests._frontend_source_scan import TEST_FILE_PATH, drop_comment_lines
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import base_table
from repo_tests._reach import declare

_ROOTS = ("autobot-frontend/src", "autobot-slm-frontend/src")
_OVERLAY = re.compile(
    r"fixed\s+inset-0"
    r"|(?<![\w-])(?:modal-overlay|modal-backdrop|dialog-overlay)"
    r"|position:\s*fixed\s*;\s*inset:\s*0"
)

PIN = 17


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
    floor=600,  # new guard: no base declaration to compute a floor from, so it pins one until it lands (#19676)
    what="vue sources in both frontends",
    roots=_ROOTS,
)


def count(paths: list[Path]) -> int:
    """Files in *paths* that spell a full-screen overlay by hand, comment lines removed."""
    return sum(1 for p in paths if _OVERLAY.search(drop_comment_lines(p.read_text(encoding="utf-8"))))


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
