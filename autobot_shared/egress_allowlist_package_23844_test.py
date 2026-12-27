# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The internal origins a package adds leave with the package; the base's stay (#23844)."""

import pytest

from autobot_shared import egress_allowlist as al
from autobot_shared.plugin_attribution import registering_for_plugin, reverse_recorded

BASE = "http://10.0.0.5:11434"
ADDED = "http://10.0.0.6:11434"
PACKAGE = "origins-23844"


@pytest.fixture(autouse=True)
def _clean():
    al.reset_internal_origin_state()
    yield
    reverse_recorded(PACKAGE)
    al.reset_internal_origin_state()


def test_a_source_leaves_with_its_package():
    al.register_internal_origin_source(lambda: [BASE])
    with registering_for_plugin(PACKAGE):
        al.register_internal_origin_source(lambda: [ADDED])
    assert {BASE, ADDED} <= al.static_internal_origins()

    assert reverse_recorded(PACKAGE) == []

    now = al.static_internal_origins()
    assert BASE in now and ADDED not in now


@pytest.mark.asyncio
async def test_a_provider_leaves_with_its_package_and_so_does_the_cached_answer():
    async def provider():
        return [ADDED]

    with registering_for_plugin(PACKAGE):
        al.register_internal_origin_provider(provider)
    assert ADDED in await al.internal_origins()

    assert reverse_recorded(PACKAGE) == []

    assert ADDED not in await al.internal_origins()


def test_a_source_the_base_already_added_stays_when_a_package_adds_it_again():
    def shared():
        return [BASE]

    al.register_internal_origin_source(shared)
    with registering_for_plugin(PACKAGE):
        al.register_internal_origin_source(shared)

    reverse_recorded(PACKAGE)

    assert BASE in al.static_internal_origins()
