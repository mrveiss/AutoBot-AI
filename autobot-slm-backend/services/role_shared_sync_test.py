# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A single-role sync never ships the browser worker without ``autobot_shared`` (#16562)."""

from types import SimpleNamespace

from services.role_shared_sync import sync_sources, sync_targets


def _ctx():
    return SimpleNamespace(source_paths=["autobot-browser-worker/"], target_path="/srv/base/autobot-browser-worker")


def test_the_browser_role_sends_the_shared_library_first_beside_the_worker():
    ctx = _ctx()

    sources = sync_sources("browser-service", ctx)

    assert [(path, c.target_path) for path, c in sources] == [
        ("autobot_shared/", "/srv/base/autobot_shared"),
        ("autobot-browser-worker/", "/srv/base/autobot-browser-worker"),
    ]
    assert ctx.target_path == "/srv/base/autobot-browser-worker", "the role's own target is untouched"


def test_the_directories_a_sync_writes_are_those_of_its_sources():
    for role_name in ("browser-service", "tts-worker"):
        ctx = _ctx()
        assert sync_targets(role_name, ctx.target_path) == [c.target_path for _, c in sync_sources(role_name, ctx)]


def test_other_roles_send_only_their_own_sources():
    assert [path for path, _ in sync_sources("tts-worker", _ctx())] == ["autobot-browser-worker/"]
