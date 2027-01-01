# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""robots.txt is read up to one shared limit of at least 500 KiB (#24260, RFC 9309)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from autobot_shared import robots_text
from autobot_shared.env_registry import REGISTRY
from autobot_shared.testkit.http_responses import streamed_content


def _response(*pieces: bytes) -> SimpleNamespace:
    return SimpleNamespace(content=streamed_content(*pieces))


def test_the_limit_is_never_below_500_kib() -> None:
    spec = REGISTRY["AUTOBOT_ROBOTS_MAX_BYTES"]
    assert spec.default == spec.range[0] == 500 * 1024
    assert robots_text.ROBOTS_MAX_BYTES >= 500 * 1024


@pytest.mark.asyncio
async def test_a_file_in_several_pieces_is_read_whole() -> None:
    response = _response(b"User-agent: *\nDisal", b"low: /private\n")
    assert await robots_text.read_robots_text(response) == "User-agent: *\nDisallow: /private\n"


@pytest.mark.asyncio
async def test_the_line_the_limit_cuts_is_dropped(monkeypatch) -> None:
    """Cut after ``Disallow: /`` the rule would block the whole site."""
    kept = b"User-agent: *\n"
    monkeypatch.setattr(robots_text, "ROBOTS_MAX_BYTES", len(kept + b"Disallow: /"))
    assert await robots_text.read_robots_text(_response(kept + b"Disallow: /private\n")) == kept.decode()


@pytest.mark.asyncio
async def test_a_carriage_return_ends_a_line_too(monkeypatch) -> None:
    kept = b"User-agent: *\rDisallow: /a\r"
    monkeypatch.setattr(robots_text, "ROBOTS_MAX_BYTES", len(kept) + 4)
    assert await robots_text.read_robots_text(_response(kept + b"Disallow: /private\r")) == kept.decode()


@pytest.mark.asyncio
async def test_a_longer_file_with_no_line_end_reads_as_empty(monkeypatch) -> None:
    monkeypatch.setattr(robots_text, "ROBOTS_MAX_BYTES", 8)
    assert await robots_text.read_robots_text(_response(b"Disallow: /private")) == ""
