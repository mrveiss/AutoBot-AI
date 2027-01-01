# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24495: a Secrets host has a raw VNC port (controls) and a web noVNC port (viewer), each a port number."""

import pytest
from fastapi import HTTPException

import api.secrets as secrets_api
from api.schemas_system import ChatSecretScope, InfrastructureHostItem, SecretCreateRequest, SecretUpdateRequest
from api.secrets_defects_20557_test import _manager
from api.user_ssh_hosts import VNC_COMPANION_HOST_KEY, host_of
from api.vnc_host_target import resolve_vnc_target
from api.vnc_host_target_22145_test import VIEWER

_META = {"host": "box.example.test", "username": "alice", "capabilities": ["ssh", "vnc"], "vnc_port": 5911}


@pytest.fixture
def manager(tmp_path, monkeypatch):
    store = _manager(tmp_path)
    monkeypatch.setattr(secrets_api, "secrets_manager", store)
    return store


def _create(manager, name: str, secret_type: str, metadata: dict) -> str:
    request = SecretCreateRequest(
        name=name, type=secret_type, scope=ChatSecretScope.GENERAL, value=f"{name}-value", metadata=metadata
    )
    return manager.create_secret(request).id


async def test_controls_use_the_raw_port_and_the_listed_host_carries_both(manager) -> None:
    host_id = _create(manager, "box", "infrastructure_host", {**_META, "novnc_port": 6190})
    _create(manager, "box-vnc", "password", {VNC_COMPANION_HOST_KEY: host_id})

    listed = InfrastructureHostItem(**host_of(VIEWER.user, host_id))
    target = await resolve_vnc_target(VIEWER, host_id)

    assert (listed.vnc_port, listed.novnc_port) == (5911, 6190)
    assert target.port == 5911


def test_a_host_saved_before_the_web_port_has_none(manager) -> None:
    host = host_of(VIEWER.user, _create(manager, "box", "infrastructure_host", _META))

    assert (host["vnc_port"], host["novnc_port"]) == (5911, None)


@pytest.mark.parametrize("field", ["vnc_port", "novnc_port"])
@pytest.mark.parametrize("value", [0, 65536, -1, "web", 59.5, True, "9" * 5000])
def test_a_value_that_is_no_port_is_refused_on_create_and_update(manager, field: str, value: object) -> None:
    metadata = {**_META, field: value}
    with pytest.raises(HTTPException) as created:
        _create(manager, "bad-box", "infrastructure_host", metadata)
    host_id = _create(manager, "box", "infrastructure_host", _META)
    with pytest.raises(HTTPException) as updated:
        manager.update_secret(host_id, SecretUpdateRequest(name="renamed", metadata=metadata))

    assert created.value.detail["fields"] == updated.value.detail["fields"] == [field]
    assert host_of(VIEWER.user, host_id)["name"] == "box"


def test_another_secret_type_keeps_its_metadata(manager) -> None:
    secret_id = _create(manager, "key", "api_key", {"vnc_port": "web"})

    manager.update_secret(secret_id, SecretUpdateRequest(metadata={"vnc_port": 0}))
