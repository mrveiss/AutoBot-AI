# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An address in a log or an event carries no query and no part of a password (#19225)."""

from __future__ import annotations

import pytest

from autobot_shared.log_url import url_without_query
from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER


@pytest.mark.parametrize(
    "url,shown",
    [
        ("https://example.org/find?q=words#top", "https://example.org/find"),
        ("https://user:pa" + "#ss@example.org/x", REDACTED_PLACEHOLDER),
        ("https://user:pa" + "?ss@example.org/x", REDACTED_PLACEHOLDER),
        ("https://a@b:pa" + "#ss@example.org/x", REDACTED_PLACEHOLDER),
        ("https://example.org/find?from=someone@example.org", REDACTED_PLACEHOLDER),
        ("https://example.org/@name/page?tab=1", "https://example.org/@name/page"),
    ],
)
def test_url_without_query_keeps_no_part_of_a_password(url: str, shown: str) -> None:
    assert url_without_query(url) == shown


def test_url_without_query_masks_a_whole_userinfo() -> None:
    shown = url_without_query("https://user:" + "secretpart@example.org/x?q=1")
    assert "user" not in shown and "secretpart" not in shown and shown.endswith("@example.org/x")
