# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A password change takes effect only when it is saved (#23755), in the user's own entry (#23759)."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from api import auth
from autobot_shared.auth.configured_users import verify_configured_user
from autobot_shared.auth.jwt_core import hash_password
from config.loader import ENV_VAR_MAPPINGS, ConfigFileUnloadableError
from config.manager import ConfigManager

_ELSEWHERE = {"password_hash": "changed-elsewhere"}  # pragma: allowlist secret
_USERS = ("someone", "jane.doe", "jane.doe@example.com")  # a configured name may hold dots
_OLD = "Old-passw0rd-for-tests"  # pragma: allowlist secret
_NEW = "New-passw0rd-for-tests"  # pragma: allowlist secret


@pytest.fixture(params=_USERS)
def setup(request, tmp_path, monkeypatch):
    """A saved user, a config manager over it, and a middleware holding the section as ``__init__`` does."""
    for name in ENV_VAR_MAPPINGS:
        monkeypatch.delenv(name, raising=False)
    user = request.param
    users = {user: {"password_hash": hash_password(_OLD), "role": "user"}}
    saved = {"security_config": {"allowed_users": users}}
    (tmp_path / "settings.json").write_text(json.dumps(saved), encoding="utf-8")
    manager = ConfigManager(config_dir=str(tmp_path))
    middleware = MagicMock()
    middleware.security_config = manager.get("security_config", {})
    middleware.hash_password = hash_password
    monkeypatch.setattr(auth, "get_auth_middleware", lambda: middleware)
    monkeypatch.setattr("config.manager.get_config_manager", lambda: manager)
    settings = tmp_path / "settings.json"
    return SimpleNamespace(manager=manager, middleware=middleware, settings=settings, user=user, root=tmp_path)


def _change_password(user: str) -> AsyncMock:
    """Run the route; returns the password-epoch mock."""
    request = SimpleNamespace(client=None)
    passwords = SimpleNamespace(current_password=_OLD, new_password=_NEW)
    with (
        patch.object(auth, "resolve_human_user", AsyncMock(return_value={"username": user})),
        patch.object(auth, "_check_password_change_rate_limit", AsyncMock()),
        patch.object(auth, "set_password_epoch", AsyncMock()) as epoch,
    ):
        asyncio.run(auth.change_password(request, passwords))
    return epoch


def _accepts(setup, password: str) -> bool:
    allowed = setup.middleware.security_config["allowed_users"]
    return verify_configured_user(allowed, setup.user, password) is not None


def _disk_is_full(setup, monkeypatch):
    def fail(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("config.sync_ops.save_changes", fail)
    return HTTPException


def _settings_file_is_broken(setup, monkeypatch):
    setup.settings.write_text("{not json", encoding="utf-8")
    return ConfigFileUnloadableError


#: Whether the manager still holds the very section the middleware does, or has reloaded since.
_ORDERS = {"shared": lambda manager: None, "reloaded": lambda manager: manager.reload()}


@pytest.mark.parametrize("reload_first", _ORDERS.values(), ids=_ORDERS.keys())
@pytest.mark.parametrize("break_the_save", [_disk_is_full, _settings_file_is_broken])
def test_a_change_that_cannot_be_saved_keeps_the_old_password(setup, monkeypatch, reload_first, break_the_save):
    reload_first(setup.manager)
    original = setup.settings.read_text(encoding="utf-8")

    with monkeypatch.context() as broken:
        error = break_the_save(setup, broken)
        with pytest.raises(error):
            _change_password(setup.user)

    assert _accepts(setup, _OLD)
    assert not _accepts(setup, _NEW)

    setup.settings.write_text(original, encoding="utf-8")  # repaired
    setup.manager.set_nested("ui.theme", "other")
    setup.manager.save_settings()
    saved = json.loads(setup.settings.read_text(encoding="utf-8"))
    assert saved["security_config"] == json.loads(original)["security_config"]


@pytest.mark.parametrize("reload_first", _ORDERS.values(), ids=_ORDERS.keys())
def test_a_saved_change_takes_effect_and_revokes_sessions(setup, reload_first):
    reload_first(setup.manager)

    epoch = _change_password(setup.user)

    assert _accepts(setup, _NEW)
    assert not _accepts(setup, _OLD)
    saved = json.loads(setup.settings.read_text(encoding="utf-8"))
    assert verify_configured_user(saved["security_config"]["allowed_users"], setup.user, _NEW)
    epoch.assert_awaited_once_with(setup.user)


def test_the_saved_password_is_the_users_own_after_a_reload(setup):
    before = set(setup.manager.get_nested("security_config.allowed_users"))

    _change_password(setup.user)
    allowed = ConfigManager(config_dir=str(setup.root)).get_nested("security_config.allowed_users")

    assert set(allowed) == before  # no entry made of a piece of the name
    assert verify_configured_user(allowed, setup.user, _NEW)
    assert not verify_configured_user(allowed, setup.user, _OLD)
    assert allowed[setup.user]["role"] == "user"


def test_another_users_concurrent_change_is_kept(setup):
    saved = json.loads(setup.settings.read_text(encoding="utf-8"))
    saved["security_config"]["allowed_users"]["other.user"] = _ELSEWHERE
    setup.settings.write_text(json.dumps(saved), encoding="utf-8")  # written by another process

    _change_password(setup.user)

    on_disk = json.loads(setup.settings.read_text(encoding="utf-8"))["security_config"]["allowed_users"]
    assert on_disk["other.user"] == _ELSEWHERE
    assert set(on_disk) == {setup.user, "other.user"}
