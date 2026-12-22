# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A sync origin source is read on every check, uncached; a raising source loses only its own origins (#23502)."""

from __future__ import annotations

import pytest

from autobot_shared import egress_allowlist as al

A = "http://10.0.0.5:11434"
B = "http://10.0.0.6:11434"


@pytest.fixture(autouse=True)
def _clean():
    al.reset_internal_origin_state()
    yield
    al.reset_internal_origin_state()


def test_a_registered_source_origin_is_admitted():
    al.register_internal_origin_source(lambda: [A + "/api"])
    assert A in al.static_internal_origins()


def test_a_changed_return_value_is_seen_on_the_next_call():
    state = [A]
    al.register_internal_origin_source(lambda: list(state))
    assert A in al.static_internal_origins()
    state[:] = [B]
    now = al.static_internal_origins()
    assert B in now and A not in now


def test_a_raising_source_drops_only_its_own_origins():
    def broken():
        raise RuntimeError("down")

    al.register_internal_origin_source(broken)
    al.register_internal_origin_source(lambda: [B])
    assert B in al.static_internal_origins()
    assert A not in al.static_internal_origins()


def test_the_snapshots_include_source_origins_and_registering_leaves_the_provider_cache_alone():
    al.register_internal_origin_source(lambda: [A])
    assert A in al.internal_origins_snapshot()
    assert A in al.internal_origins_snapshot_if_complete()
    assert al.internal_origin_cache_warm()


@pytest.mark.asyncio
async def test_internal_origins_include_source_origins():
    al.register_internal_origin_source(lambda: [A])
    assert A in await al.internal_origins()
