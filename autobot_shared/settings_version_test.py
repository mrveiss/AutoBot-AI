# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The settings version token: stable, content-derived, and strict about a stale ``If-Match`` (#18493)."""

import pytest

from autobot_shared.settings_version import (
    STALE_VERSION_CODE,
    StaleSettingsVersion,
    compute_settings_version,
    ensure_version_matches,
    format_etag,
    parse_if_match,
    stale_version_detail,
)


def test_the_token_ignores_key_order_and_follows_any_value() -> None:
    assert compute_settings_version({"a": 1, "b": {"c": 2}}) == compute_settings_version({"b": {"c": 2}, "a": 1})
    assert compute_settings_version({"a": 1}) != compute_settings_version({"a": 2})


@pytest.mark.parametrize("header", ['"abc"', "abc", 'W/"abc"', '  "abc" '])
def test_if_match_forms_parse_to_the_bare_token(header: str) -> None:
    assert parse_if_match(header) == "abc"


@pytest.mark.parametrize("header", [None, "", "   "])
def test_an_absent_if_match_is_none(header) -> None:
    assert parse_if_match(header) is None


def test_the_etag_round_trips_through_if_match() -> None:
    token = compute_settings_version({"x": 1})
    assert parse_if_match(format_etag(token)) == token


def test_a_stale_token_raises_and_carries_the_current_one() -> None:
    with pytest.raises(StaleSettingsVersion) as stale:
        ensure_version_matches("old", "new")
    assert stale.value.current == "new"
    assert stale_version_detail("new")["code"] == STALE_VERSION_CODE


@pytest.mark.parametrize("expected", [None, "*", "same"])
def test_absent_wildcard_and_current_tokens_pass(expected) -> None:
    ensure_version_matches(expected, "same")
