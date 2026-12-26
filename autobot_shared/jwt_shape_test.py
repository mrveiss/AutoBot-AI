# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``JWT_RE`` finds what the plain three-segment search finds, without its quadratic cost (#23632)."""

from __future__ import annotations

import re
import time
import tracemalloc

import pytest

from autobot_shared.fake_credentials import jwt_token
from autobot_shared.jwt_shape import JWT_RE

#: The search ``JWT_RE`` replaces: the same tokens, at quadratic cost on a long ``-eyJ`` run.
_PLAIN = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_JWT = jwt_token()


@pytest.mark.parametrize(
    "template",
    ["{}", "Bearer {}", "token-{}", "session_{}", "a-{}-b", "{0} {0}", "{0}.{0}", "eyJab-{}", "{}--", "x\n{}."],
)
def test_the_same_spans_are_found_as_by_the_plain_search(template: str) -> None:
    text = template.format(_JWT)
    assert [m.span("jwt") for m in JWT_RE.finditer(text)] == [m.span() for m in _PLAIN.finditer(text)]


@pytest.mark.parametrize("unit", ["-eyJ", "-eyJ00000000", "eyJ00000000.", "a1b2"])
def test_a_long_line_is_searched_quickly(unit: str) -> None:
    line = (unit * (100_000 // len(unit) + 1))[:100_000]
    started = time.perf_counter()
    list(JWT_RE.finditer(line))
    assert time.perf_counter() - started < 1.0


def _peak_bytes_searching(text: str) -> int:
    """Peak bytes allocated while ``JWT_RE`` walks *text*, its matches not kept."""
    started_here = not tracemalloc.is_tracing()
    if started_here:
        tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        before = tracemalloc.get_traced_memory()[0]
        for _match in JWT_RE.finditer(text):
            pass
        return tracemalloc.get_traced_memory()[1] - before
    finally:
        if started_here:
            tracemalloc.stop()


@pytest.mark.parametrize("unit", ["a", "-", "_eyJ", "a1b2"])
def test_a_long_run_is_searched_without_per_character_state(unit: str) -> None:
    """Under one byte per character walked; the greedy ``*`` walk kept about 79, so memory grew with the run."""
    run = (unit * (1_000_000 // len(unit) + 1))[:1_000_000]
    peak = _peak_bytes_searching(run)
    assert peak < len(run), f"{peak:,} bytes allocated walking a {len(run):,}-character run"
