# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one rule for a code source id (#17758, #22401)."""

import pytest

from autobot_shared.source_id import require_source_id


@pytest.mark.parametrize("source_id", ["3f2b8c1e-0d4a-4c55-9a7e-1b2c3d4e5f60", "root-0123456789abcdef", "a", "a" * 128])
def test_a_well_formed_id_is_returned_as_given(source_id: str) -> None:
    assert require_source_id(source_id, "key") == source_id


@pytest.mark.parametrize("source_id", [None, ""])
def test_a_missing_id_is_refused_and_the_message_names_the_thing(source_id) -> None:
    with pytest.raises(ValueError, match="unscoped cache key"):
        require_source_id(source_id, "cache key")


@pytest.mark.parametrize(
    "source_id", ["*", "a?", "[ab]", "a:b", "../a", "a\\b", "a b", " ", "a" * 129, "a\n", "\na", "\u00e4"]
)
def test_a_malformed_id_is_refused(source_id: str) -> None:
    with pytest.raises(ValueError, match="malformed source_id"):
        require_source_id(source_id, "cache key")
