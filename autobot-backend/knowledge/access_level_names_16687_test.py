# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``AccessLevel`` and ``ScopeLevel`` share no member name, and the stored values did not move (#16687)."""

from autobot_shared.scoping import ScopeLevel
from knowledge.ownership import AccessLevel


def test_no_member_name_means_one_thing_as_an_access_level_and_another_as_a_scope():
    assert set(AccessLevel.__members__) & set(ScopeLevel.__members__) == set()


def test_the_stored_and_sent_values_are_unchanged():
    assert {level.value for level in AccessLevel} == {"autobot", "general", "system", "user"}
    assert AccessLevel("system") is AccessLevel.CAPABILITY_DOC
    assert AccessLevel("user") is AccessLevel.USER_CONTENT
