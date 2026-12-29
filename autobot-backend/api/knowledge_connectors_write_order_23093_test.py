# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The connector record is written before the credential store, and taken back when the store write fails (#23093)."""

import asyncio
import json
import uuid
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import fakeredis
import fakeredis.aioredis
import pytest
from cryptography.fernet import Fernet
from fastapi import BackgroundTasks, HTTPException

import knowledge.connectors.gitlab  # noqa: F401 — register gitlab
from api import _connector_auth_validation as cav
from api import _connector_keys as keys
from api import _connector_sync_claim as claims
from api import knowledge_connectors as mod
from knowledge.connectors import sync_lease
from knowledge.connectors.credential_store import VAULT_READ_ENV, VAULT_WRITE_ENV, ConnectorCredentialStore
from knowledge.connectors.models import ConnectorConfig
from knowledge.schemas.connectors import CreateConnectorRequest, UpdateConnectorRequest
from services.secrets_service import SecretsService

_URL = "https://gl.example.org"
_OTHER_URL = "https://gl2.example.org"
_OLD = "old-fake-value"
_NEW = "new-fake-value"
_USER = {"user_id": "u1"}
_PAST = "2000-01-01T00:00:00+00:00"


@pytest.fixture(autouse=True)
def _legacy_store_only(monkeypatch):
    monkeypatch.setenv(VAULT_READ_ENV, "false")
    monkeypatch.setenv(VAULT_WRITE_ENV, "false")


@pytest.fixture
def secrets(tmp_path):
    return SecretsService(db_path=str(tmp_path / "secrets.db"), encryption_key=Fernet.generate_key().decode())


@pytest.fixture
def store(secrets):
    return ConnectorCredentialStore(secrets)


@pytest.fixture
def redis(store):
    """The record and lease Redis, plus the route's other collaborators."""
    server = fakeredis.FakeServer()
    records = fakeredis.FakeRedis(server=server)
    leases = AsyncMock(return_value=fakeredis.aioredis.FakeRedis(server=server))
    scheduler = MagicMock(stop=AsyncMock(), start=AsyncMock())
    with (
        patch.object(mod, "get_redis_client", return_value=records),
        patch.object(keys, "get_redis_client", return_value=records),
        patch("autobot_shared.leader_lease.get_async_redis_client", leases),
        patch("knowledge.connectors.sync_lease.get_async_redis_client", leases),
        patch.object(cav, "get_credential_store", return_value=store),
        patch.object(mod, "get_credential_store", return_value=store),
        patch.object(mod, "get_connector_scheduler", return_value=scheduler),
        patch("autobot_shared.url_safety.is_public_url_async", AsyncMock(return_value=True)),
    ):
        yield records


def _active(secrets) -> list:
    return secrets.list_secrets()


def _value(secrets, secret_id) -> str:
    return secrets.get_secret(secret_id=secret_id, include_value=True)["value"]


def _record(secret_id=None, config=None) -> ConnectorConfig:
    cfg = ConnectorConfig(connector_id="c1", connector_type="gitlab", name="n", config=config or {"gitlab_url": _URL})
    cfg.secret_id, cfg.owner_id = secret_id, "u1"
    return cfg


def _seed(redis, cfg) -> dict:
    redis.set("connector:%s" % cfg.connector_id, json.dumps(keys.record_data(cfg)))
    return _stored(redis)


def _stored(redis, connector_id="c1"):
    raw = redis.get("connector:%s" % connector_id)
    return None if raw is None else json.loads(raw)


def _connector_ids(redis) -> list:
    return [key.decode().split(":", 1)[1] for key in redis.keys("connector:*")]


def _put(value=_NEW, url=_URL) -> UpdateConnectorRequest:
    return UpdateConnectorRequest(config={"gitlab_url": url, "key": value})


async def _refused(call, status: int) -> HTTPException:
    with pytest.raises(HTTPException) as caught:
        await call
    assert caught.value.status_code == status, caught.value.detail
    return caught.value


async def _existing_secret(store) -> str:
    cfg = _record()
    with patch.object(cav, "get_credential_store", return_value=store):
        pending = await cav.apply_credential_update(cfg, _put(_OLD))
        await pending.apply()
    return cfg.secret_id


def _record_store_down():
    return patch.object(mod, "_save_connector", AsyncMock(side_effect=ConnectionError("record store down")))


def _disk_full(*_args, **_kwargs):
    raise OSError("disk full " + _NEW)


@pytest.mark.asyncio
async def test_a_failed_record_write_on_the_first_credential_stores_no_secret(secrets, redis):
    _seed(redis, _record())
    with _record_store_down() as save:
        await _refused(mod.update_connector("c1", _put()), 500)
    save.assert_awaited_once()
    assert _active(secrets) == []


@pytest.mark.asyncio
async def test_a_failed_record_write_on_a_rotate_keeps_the_old_credential(secrets, store, redis):
    secret_id = await _existing_secret(store)
    _seed(redis, _record(secret_id))
    with _record_store_down() as save:
        await _refused(mod.update_connector("c1", _put()), 500)
    save.assert_awaited_once()
    assert _OLD in _value(secrets, secret_id) and _NEW not in _value(secrets, secret_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("rotate", [False, True], ids=["create", "rotate"])
async def test_a_host_check_that_fails_the_second_time_changes_nothing(secrets, store, redis, rotate):
    secret_id = await _existing_secret(store) if rotate else None
    before = _seed(redis, _record(secret_id))
    with patch("autobot_shared.url_safety.is_public_url_async", AsyncMock(side_effect=[True, False])):
        await _refused(mod.update_connector("c1", _put()), 422)
    assert _stored(redis) == before
    if rotate:
        assert _OLD in _value(secrets, secret_id)
    else:
        assert _active(secrets) == []


@pytest.mark.asyncio
async def test_a_failed_store_write_leaves_a_clear_text_record_working_as_before(secrets, redis):
    before = _seed(redis, _record(config={"gitlab_url": _URL, "key": _OLD}))
    with patch.object(cav, "logger") as log, patch.object(secrets, "create_secret", side_effect=_disk_full):
        error = await _refused(mod.update_connector("c1", _put(url=_OTHER_URL)), 503)
    assert "nothing was saved" in error.detail
    assert _NEW not in error.detail and _NEW not in str(log.error.call_args)
    assert _stored(redis) == before and _active(secrets) == []

    await mod.update_connector("c1", _put())

    assert _stored(redis)["config"] == {"gitlab_url": _URL}
    assert _NEW in _value(secrets, cav.reserved_secret_id("c1"))


@pytest.mark.asyncio
async def test_a_failed_rotate_puts_the_record_back(secrets, store, redis):
    secret_id = await _existing_secret(store)
    before = _seed(redis, _record(secret_id))
    with patch.object(secrets, "update_secret", side_effect=_disk_full):
        error = await _refused(mod.update_connector("c1", _put(url=_OTHER_URL)), 503)
    assert "nothing was saved" in error.detail
    assert _stored(redis) == before and _OLD in _value(secrets, secret_id)


@pytest.mark.asyncio
async def test_a_failed_undo_says_so_and_saving_again_completes_it(secrets, redis):
    _seed(redis, _record())
    with (
        patch.object(secrets, "create_secret", side_effect=_disk_full),
        patch.object(cav, "undo_record_write", AsyncMock(side_effect=ConnectionError("down"))),
    ):
        error = await _refused(mod.update_connector("c1", _put()), 503)
    assert "could not be undone" in error.detail
    assert _stored(redis)["secret_id"] == cav.reserved_secret_id("c1") and _active(secrets) == []

    await mod.update_connector("c1", _put())

    assert [s["id"] for s in _active(secrets)] == [cav.reserved_secret_id("c1")]


@pytest.mark.asyncio
@pytest.mark.parametrize("meanwhile", ["changed", "deleted"])
async def test_the_undo_leaves_a_record_somebody_else_changed_or_deleted(secrets, redis, meanwhile):
    _seed(redis, _record())

    def interfere_then_fail(*_args, **_kwargs):
        if meanwhile == "deleted":
            redis.delete("connector:c1")
        else:
            redis.set("connector:c1", json.dumps({**_stored(redis), "name": "theirs"}))
        _disk_full()

    with patch.object(secrets, "create_secret", side_effect=interfere_then_fail):
        await _refused(mod.update_connector("c1", _put()), 503)
    assert _stored(redis) is None if meanwhile == "deleted" else _stored(redis)["name"] == "theirs"


@pytest.mark.asyncio
async def test_the_second_save_never_brings_back_a_deleted_connector(redis):
    written = keys.record_data(_record())
    assert await keys.set_record_config("c1", written, {"gitlab_url": _URL}) is False
    assert _stored(redis) is None


@pytest.mark.asyncio
async def test_a_failed_second_save_keeps_the_copy_until_the_credential_is_entered_again(secrets, redis):
    _seed(redis, _record(config={"gitlab_url": _URL, "key": _OLD}))
    with patch.object(cav, "set_record_config", AsyncMock(side_effect=ConnectionError("down"))):
        error = await _refused(mod.update_connector("c1", _put()), 503)
    assert "enter the credential again" in error.detail
    assert _stored(redis)["config"]["key"] == _OLD and _NEW in _value(secrets, cav.reserved_secret_id("c1"))

    await mod.update_connector("c1", _put())

    assert _stored(redis)["config"] == {"gitlab_url": _URL}


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["revoked", "expired"])
async def test_a_named_secret_that_is_not_active_is_neither_overwritten_nor_revived(secrets, store, redis, state):
    secret_id = await _existing_secret(store)
    if state == "revoked":
        secrets.delete_secret(secret_id=secret_id)
    else:
        secrets.update_secret(secret_id=secret_id, expires_at=_PAST)
    before = _seed(redis, _record(secret_id))
    with patch.object(secrets, "update_secret") as update:
        error = await _refused(mod.update_connector("c1", _put()), 409)
    assert "revoked or expired" in error.detail
    assert _stored(redis) == before
    assert secrets.get_secret(secret_id=secret_id) is None
    update.assert_not_called()


@pytest.mark.asyncio
async def test_two_edits_that_both_add_the_first_credential_leave_one_secret(secrets, redis):
    """Both load the record before either saves it."""
    first, second = _record(), _record()
    one = await cav.apply_credential_update(first, _put(_OLD))
    two = await cav.apply_credential_update(second, _put(_NEW))
    await one.apply()
    await two.apply()
    assert first.secret_id == second.secret_id and len(_active(secrets)) == 1
    assert _NEW in _value(secrets, first.secret_id)


@contextmanager
def _create_route(healthy=True):
    instance = MagicMock(test_connection=AsyncMock(return_value=healthy))
    load = AsyncMock(return_value=instance)
    with (
        patch.object(mod, "_load_or_create_instance", load),
        patch.object(mod, "_maybe_schedule", AsyncMock()),
    ):
        yield load


def _post():
    request = CreateConnectorRequest(connector_type="gitlab", name="n", config={"gitlab_url": _URL, "key": _NEW})
    return mod.create_connector(request, BackgroundTasks(), user=_USER)


@pytest.mark.asyncio
async def test_create_stores_the_secret_under_the_id_the_record_names(secrets, redis):
    with _create_route() as load:
        result = await _post()
    record = _stored(redis, result["connector_id"])
    assert load.await_args.args[0].config["key"] == _NEW, "the connection test needs the credential"
    assert "key" not in record["config"] and [s["id"] for s in _active(secrets)] == [record["secret_id"]]


@pytest.mark.asyncio
async def test_create_with_a_failed_record_write_stores_no_secret(secrets, redis):
    with _create_route(), _record_store_down() as save:
        await _refused(_post(), 500)
    save.assert_awaited_once()
    assert _active(secrets) == []


@pytest.mark.asyncio
async def test_create_with_a_failed_connection_test_stores_and_deletes_nothing(secrets, redis):
    with _create_route(healthy=False), patch.object(secrets, "delete_secret") as delete:
        await _refused(_post(), 400)
    assert _active(secrets) == []
    delete.assert_not_called()


@pytest.mark.asyncio
async def test_create_whose_connection_test_raises_keeps_no_instance(secrets, redis):
    with _create_route() as load, patch.object(mod.ConnectorRegistry, "remove_instance") as remove:
        load.return_value.test_connection.side_effect = OSError("unreachable")
        await _refused(_post(), 500)

    remove.assert_called_once()
    assert _connector_ids(redis) == [] and _active(secrets) == []


@pytest.mark.asyncio
async def test_create_with_a_failed_store_write_leaves_no_connector_and_saving_again_makes_one(secrets, redis):
    with _create_route(), patch.object(mod.ConnectorRegistry, "remove_instance") as remove:
        with patch.object(secrets, "create_secret", side_effect=_disk_full):
            error = await _refused(_post(), 503)
        assert "nothing was saved" in error.detail
        assert _connector_ids(redis) == [] and _active(secrets) == []
        remove.assert_called_once()

        result = await _post()

    assert _connector_ids(redis) == [result["connector_id"]] and len(_active(secrets)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["create", "update"])
async def test_a_delete_cannot_land_between_the_record_and_the_credential(secrets, store, redis, route):
    real_store, refusals = store.store, []

    async def delete_then_store(connector_id, *args, **kwargs):
        refusals.append((await _refused(mod.delete_connector(connector_id), 409)).status_code)
        return await real_store(connector_id, *args, **kwargs)

    if route == "update":
        _seed(redis, _record())
    with _create_route(), patch.object(store, "store", delete_then_store):
        await (mod.update_connector("c1", _put()) if route == "update" else _post())
    (connector_id,) = _connector_ids(redis)
    assert refusals == [409] and _stored(redis, connector_id)["secret_id"] == _active(secrets)[0]["id"]

    await mod.delete_connector(connector_id)  # free again once the change is done

    assert _connector_ids(redis) == [] and _active(secrets) == []


def test_a_reserved_id_is_stored_once_and_never_overwritten(secrets):
    reserved = str(uuid.uuid4())
    kwargs = {"name": "n", "secret_type": "connector_api_key", "secret_id": reserved}  # pragma: allowlist secret
    assert secrets.create_secret(value=_OLD, **kwargs)["id"] == reserved
    with pytest.raises(ValueError):
        secrets.create_secret(value=_NEW, **kwargs)
    assert _value(secrets, reserved) == _OLD


@pytest.mark.parametrize(
    "rest", [":history", ":job:current", ":checkpoint", "schedule:c1", "scheduler:leader", "sync:c1", "oauth:state:x"]
)
def test_only_the_record_itself_counts_as_a_connector(rest):
    key = f"connector:c1{rest}" if rest.startswith(":") else f"connector:{rest}"
    assert not keys.is_config_key(key)
    assert keys.is_config_key("connector:c1") and keys.is_config_key(f"connector:{uuid.uuid4()}")


@contextmanager
def _tested_with(on_test):
    """A stand-in instance whose connection test runs *on_test* with the config it was built from."""
    built = []

    async def load(cfg):
        async def test_connection():
            return await on_test(cfg)

        built.append(cfg)
        return MagicMock(test_connection=test_connection, sync=AsyncMock())

    with patch.object(mod, "_load_or_create_instance", load):
        yield built


@pytest.mark.asyncio
@pytest.mark.parametrize("call", ["test", "sync"])
async def test_a_test_or_manual_sync_is_refused_while_the_connector_is_changing(store, redis, call):
    _seed(redis, _record(await _existing_secret(store)))
    tasks = BackgroundTasks()
    async with claims.connector_write_lease("c1"):
        if call == "test":
            await _refused(mod.test_connector_connection("c1"), 409)
        else:
            await _refused(mod.trigger_sync("c1", tasks), 409)
    assert tasks.tasks == [] and not await sync_lease.sync_lease_held("c1")


@pytest.mark.asyncio
async def test_the_write_lease_is_free_again_before_the_connector_is_reached(store, redis):
    _seed(redis, _record(await _existing_secret(store)))

    async def claim_it(cfg):
        async with claims.connector_write_lease("c1"):
            return cfg.config["key"] == _OLD

    with _tested_with(claim_it):
        assert await mod.test_connector_connection("c1") == {"connector_id": "c1", "healthy": True}


async def _manual_run(redis, meanwhile=None) -> tuple:
    """Press Sync, apply *meanwhile* after the answer, run the job; the built instance and the history entries."""
    tasks = BackgroundTasks()
    await mod.trigger_sync("c1", tasks)
    if meanwhile is not None:
        await meanwhile()
    instance = MagicMock(sync=AsyncMock(return_value=None))
    with (
        patch.object(mod, "_load_or_create_instance", AsyncMock(return_value=instance)) as build,
        patch.object(mod, "_append_history", AsyncMock()) as history,
    ):
        await tasks()
    return build, [call.args[1] for call in history.await_args_list]


@pytest.mark.asyncio
async def test_a_manual_sync_reads_the_connector_when_it_runs(store, redis):
    _seed(redis, _record(await _existing_secret(store)))

    async def edit():
        await mod.update_connector("c1", _put())

    build, _ = await _manual_run(redis, edit)

    assert build.await_args.args[0].config["key"] == _NEW


@pytest.mark.asyncio
async def test_a_manual_sync_of_a_connector_deleted_after_the_answer_does_not_run(store, redis):
    _seed(redis, _record(await _existing_secret(store)))

    async def delete():
        redis.delete("connector:c1")

    build, history = await _manual_run(redis, delete)

    build.assert_not_awaited()
    assert history == []


@pytest.mark.asyncio
async def test_a_manual_sync_that_finds_the_connector_still_changing_is_recorded(store, redis):
    _seed(redis, _record(await _existing_secret(store)))
    held = []

    async def start_a_change():
        held.append(await sync_lease.claim_connector_write("c1"))

    with patch.object(claims, "_READ_WAIT_S", 0.2):
        build, (entry,) = await _manual_run(redis, start_a_change)

    build.assert_not_awaited()
    assert (entry["status"], entry["errors"]) == ("failed", ["The connector was being changed; try again."])
    await held[0].release()


@pytest.mark.asyncio
@pytest.mark.parametrize("call", ["test", "sync"])
async def test_a_test_or_manual_sync_waits_for_a_lease_held_only_for_a_moment(store, redis, call):
    _seed(redis, _record(await _existing_secret(store)))
    lease = await sync_lease.claim_connector_write("c1")

    async def give_back():
        await asyncio.sleep(0.3)
        await lease.release()

    pressed = mod.test_connector_connection("c1") if call == "test" else mod.trigger_sync("c1", BackgroundTasks())
    with _tested_with(AsyncMock(return_value=True)):
        answer, _ = await asyncio.gather(pressed, give_back())

    assert answer["connector_id"] == "c1"


@pytest.mark.asyncio
async def test_a_type_that_is_not_registered_takes_no_credential(secrets, redis):
    cfg = _record()
    cfg.connector_type = "not_registered"
    before = _seed(redis, cfg)
    request = UpdateConnectorRequest(config={"gitlab_url": _URL, "nested": [{"api_key": _NEW}]})
    await _refused(mod.update_connector("c1", request), 422)
    assert _stored(redis) == before and _active(secrets) == []

    await mod.update_connector("c1", UpdateConnectorRequest(config={"gitlab_url": _OTHER_URL, "api_key": ""}))

    assert _stored(redis)["config"]["gitlab_url"] == _OTHER_URL


@pytest.mark.asyncio
async def test_a_secret_revoked_during_a_rotate_is_reported_as_not_active(secrets, store, redis):
    secret_id = await _existing_secret(store)
    before = _seed(redis, _record(secret_id))
    real_update = secrets.update_secret

    def revoke_then_update(*args, **kwargs):
        secrets.delete_secret(secret_id=secret_id)
        return real_update(*args, **kwargs)

    with patch.object(secrets, "update_secret", side_effect=revoke_then_update):
        error = await _refused(mod.update_connector("c1", _put()), 409)
    assert "revoked or expired" in error.detail and _stored(redis) == before


@pytest.mark.asyncio
async def test_a_lease_lost_before_the_store_write_takes_the_record_back(secrets, redis):
    before = _seed(redis, _record())
    real_save = mod._save_connector

    async def save_then_lose_the_lease(cfg):
        await real_save(cfg)
        sync_lease._LEASE_LOST.get().set()

    with patch.object(mod, "_save_connector", save_then_lose_the_lease):
        await _refused(mod.update_connector("c1", _put()), 503)
    assert _stored(redis) == before and _active(secrets) == []
