# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The realtime provider switch is one for every worker, and audio goes only to the provider shown (#23708)."""

from __future__ import annotations

import importlib.util
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from voice_processing.realtime import registry


def _worker(name: str):
    """A registry of its own, as another backend worker process loads it: no module state is shared."""
    spec = importlib.util.spec_from_file_location(name, registry.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._config_selected = lambda: ""
    return module


@pytest.fixture()
def settings(tmp_path, monkeypatch):
    """The real settings reader and writer over a temporary settings file."""
    import config
    from config.manager import ConfigManager

    (tmp_path / "settings.json").write_text("{}", encoding="utf-8")
    manager = ConfigManager(config_dir=str(tmp_path))
    monkeypatch.setattr(config, "config_manager", manager, raising=False)
    return tmp_path / "settings.json"


def test_a_switch_made_in_one_worker_is_seen_by_the_other_and_after_a_restart(settings):
    first, second = _worker("worker_one"), _worker("worker_two")
    assert second.get_active_provider_id() == ""

    first.set_active_provider("gemini")

    assert second.get_active_provider_id() == "gemini"
    assert _worker("after_restart").get_active_provider_id() == "gemini"


def test_clearing_returns_every_worker_to_the_configured_choice(settings):
    first, second = _worker("worker_one"), _worker("worker_two")
    second._config_selected = lambda: "openai"
    first.set_active_provider("gemini")

    first.set_active_provider(None)

    assert second.get_active_provider_id() == "openai"
    assert first.get_active_provider_id() == ""  # configured with none


def test_an_unreadable_store_refuses_instead_of_using_the_configured_provider(settings):
    worker = _worker("worker_one")
    worker._config_selected = lambda: "openai"
    settings.write_text("{not json", encoding="utf-8")

    with patch.object(worker.OpenAIRealtimeProvider, "_api_key", return_value="sk-test"):
        with pytest.raises(worker.RealtimeProviderError) as refused:
            worker.get_active_realtime_provider()

    assert refused.value.status == 503


@pytest.mark.asyncio
@pytest.mark.parametrize("shown", ["", "gemini"], ids=["nothing-shown", "another-shown"])
async def test_a_session_for_a_provider_the_user_was_not_shown_is_refused(shown):
    from api.realtime_session import create_realtime_session

    provider = MagicMock(provider_id="openai")
    with patch("api.realtime_session.get_active_realtime_provider", return_value=provider):
        with pytest.raises(HTTPException) as refused:
            await create_realtime_session(sdp="v=0", session="{}", provider=shown, current_user={"user_id": "u1"})

    assert refused.value.status_code == 409
    provider.negotiate.assert_not_called()
