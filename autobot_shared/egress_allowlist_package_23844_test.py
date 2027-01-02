# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The internal origins a package adds leave with the package; the base's stay (#23844)."""

from types import SimpleNamespace

import pytest

from autobot_shared import egress_allowlist as al
from autobot_shared.plugin_attribution import registering_for_plugin, reverse_recorded
from autobot_shared.plugin_sdk.base import PluginRegistry, PluginStatus
from autobot_shared.plugin_sdk.hooks import set_activity_refresher

BASE = "http://10.0.0.5:11434"
ADDED = "http://10.0.0.6:11434"
PACKAGE = "origins-23844"


@pytest.fixture(autouse=True)
def package(monkeypatch):
    """A stand-in for the loaded package, whose status the test sets."""
    plugin = SimpleNamespace(status=PluginStatus.ENABLED)
    monkeypatch.setitem(PluginRegistry._plugins, PACKAGE, plugin)
    al.reset_internal_origin_state()
    yield plugin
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


def test_a_source_counts_only_while_its_package_is_enabled(package):
    with registering_for_plugin(PACKAGE):
        al.register_internal_origin_source(lambda: [ADDED])
    assert ADDED in al.static_internal_origins()

    package.status = PluginStatus.DISABLED
    assert ADDED not in al.static_internal_origins()

    package.status = PluginStatus.ENABLED
    assert ADDED in al.static_internal_origins()


@pytest.mark.asyncio
async def test_a_provider_is_not_asked_while_its_package_is_disabled(package):
    async def provider():
        pytest.fail("a provider of a disabled package was asked")

    with registering_for_plugin(PACKAGE):
        al.register_internal_origin_provider(provider)
    package.status = PluginStatus.DISABLED

    assert ADDED not in await al.internal_origins()


@pytest.mark.asyncio
async def test_a_cached_answer_counts_only_while_its_package_is_enabled(package):
    async def provider():
        return [ADDED]

    with registering_for_plugin(PACKAGE):
        al.register_internal_origin_provider(provider)
    assert ADDED in await al.internal_origins()
    assert ADDED in al.internal_origins_snapshot()

    package.status = PluginStatus.DISABLED

    assert ADDED not in al.internal_origins_snapshot()
    assert ADDED not in (al.internal_origins_snapshot_if_complete() or ())
    assert ADDED not in await al.internal_origins()
    assert al.internal_origin_cache_warm(), "the providers still in force have answered"


@pytest.mark.asyncio
async def test_an_answer_that_comes_after_its_package_was_disabled_does_not_count(package):
    async def provider():
        package.status = PluginStatus.DISABLED
        return [ADDED]

    with registering_for_plugin(PACKAGE):
        al.register_internal_origin_provider(provider)

    assert ADDED not in await al.internal_origins()
    assert ADDED not in al.internal_origins_snapshot()


def test_a_source_the_base_adds_after_a_package_is_the_bases(package):
    def shared():
        return [BASE]

    with registering_for_plugin(PACKAGE):
        al.register_internal_origin_source(shared)
    al.register_internal_origin_source(shared)
    package.status = PluginStatus.DISABLED
    assert BASE in al.static_internal_origins()

    reverse_recorded(PACKAGE)

    assert BASE in al.static_internal_origins()


@pytest.mark.asyncio
async def test_a_disable_made_elsewhere_is_read_before_the_origins_are_answered(package):
    async def provider():
        return [ADDED]

    async def disabled_by_another_process():
        package.status = PluginStatus.DISABLED

    with registering_for_plugin(PACKAGE):
        al.register_internal_origin_provider(provider)
    assert ADDED in await al.internal_origins()

    set_activity_refresher(disabled_by_another_process)
    try:
        assert ADDED not in await al.internal_origins()
    finally:
        set_activity_refresher(None)
