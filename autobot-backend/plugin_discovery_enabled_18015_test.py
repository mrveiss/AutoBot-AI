# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``GET /plugins/discover`` says whether each package is enabled, or that it does not know (#18015)."""

import asyncio
import json
import logging
from unittest.mock import AsyncMock

import pytest

import plugin_enable_state
from autobot_shared.plugin_sdk.loader import PluginLoader
from plugin_enable_state import discovery_with_state

_NAME = "listed_18015"


def _loader(tmp_path, **more) -> PluginLoader:
    directory = tmp_path / _NAME
    directory.mkdir()
    manifest = {
        "name": _NAME,
        "version": "1.0.0",
        "display_name": _NAME,
        "description": "planted",
        "author": "mrveiss",
        "entry_point": f"{_NAME}.main",
        **more,
    }
    (directory / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    return PluginLoader(plugin_dirs=[tmp_path])


class _Store:
    def __init__(self, **enabled_names) -> None:
        self.enabled_names = AsyncMock(**enabled_names)


@pytest.mark.asyncio
@pytest.mark.parametrize("names, expected", [({_NAME}, True), (set(), False)], ids=["enabled", "disabled"])
async def test_each_discovered_package_says_whether_it_is_enabled(tmp_path, names, expected) -> None:
    """Protects the ``entry["enabled"]`` assignment in ``with_enabled``."""
    listing = await discovery_with_state(_loader(tmp_path), _Store(return_value=names))

    assert [(entry["name"], entry["enabled"]) for entry in listing.discovered] == [(_NAME, expected)]


@pytest.mark.asyncio
async def test_an_unreadable_table_is_unknown_and_logs_no_exception_text(tmp_path, caplog) -> None:
    """Protects the ``except`` of ``with_enabled``."""
    with caplog.at_level(logging.WARNING):
        listing = await discovery_with_state(_loader(tmp_path), _Store(side_effect=OSError("secret-store-18015")))

    assert [entry["enabled"] for entry in listing.discovered] == [None]
    assert "OSError" in caplog.text and "secret-store-18015" not in caplog.text


@pytest.mark.asyncio
async def test_a_slow_table_is_unknown_and_discovery_still_answers(tmp_path, monkeypatch) -> None:
    """Protects both bounds: ``_BoundedNames`` for the listing's read and the ``wait_for`` of ``with_enabled``."""

    async def slow():
        await asyncio.sleep(60)

    monkeypatch.setattr(plugin_enable_state, "PLUGIN_ENABLE_READ_TIMEOUT_S", 0.01)
    store = _Store(side_effect=slow)
    loader = _loader(tmp_path, dependencies=["other_18015"])  # something required: the listing reads too

    listing = await asyncio.wait_for(discovery_with_state(loader, store), 5)

    assert [entry["enabled"] for entry in listing.discovered] == [None]
