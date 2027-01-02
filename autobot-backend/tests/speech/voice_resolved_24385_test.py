# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The voice a request does not name comes from a readable personality index, read once (#24385)."""

import json
from unittest.mock import patch

import pytest

PROFILES = {"default": "own00001", "custom": "pers0001"}


def _manager(module, tmp_path, index: str):
    """A real manager over *tmp_path*, with the two profiles of ``PROFILES`` and *index* as the index file."""
    manager = module.PersonalityManager()
    manager._dir = tmp_path
    manager._index_path = tmp_path / "index.json"
    for pid, voice in PROFILES.items():
        profile = {"id": pid, "name": pid, "voice_id": voice}
        (tmp_path / f"{pid}.json").write_text(json.dumps(profile), encoding="utf-8")
    manager._index_path.write_text(index, encoding="utf-8")
    return manager


@pytest.mark.parametrize("index", ["not json", "[]", "{}", '{"active_id": null}'])
def test_an_unnamed_voice_is_the_default_one_when_the_index_names_no_profile(
    real_personality_service, tmp_path, index
) -> None:
    module = real_personality_service
    manager = _manager(module, tmp_path, index)
    with patch.object(module, "get_personality_manager", return_value=manager):
        assert module.resolve_voice_id("", "en") == ""


def test_the_index_is_read_once_where_it_is_required(real_personality_service, tmp_path) -> None:
    module = real_personality_service
    manager = _manager(module, tmp_path, '{"active_id": "custom", "enabled": true, "profiles": []}')
    load, index_reads = module._load_json, []

    def _readable_only_once(path):
        if path == manager._index_path:
            index_reads.append(path)
            if len(index_reads) > 1:
                raise OSError("no longer readable")
        return load(path)

    with patch.object(module, "_load_json", side_effect=_readable_only_once):
        profile = manager.get_active_profile(require_index=True)
    assert (profile.id, len(index_reads)) == ("custom", 1)
