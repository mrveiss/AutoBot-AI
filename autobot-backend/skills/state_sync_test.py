# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every worker follows the stored skill state (#24534): two managers over one store."""

import asyncio
import logging

import pytest

from skills import state_sync
from skills.base_skill import SkillConfigField, SkillManifest
from skills.manager import SkillManager
from skills.registry import SkillRegistry
from tests._behaviour_app import behaviour_client, build_app


class _Store:
    """The Redis calls skill state makes, over one dict shared by all workers."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.down = False
        self.reads = 0

    def _check(self) -> None:
        if self.down:
            raise ConnectionError("down")

    async def get(self, key):
        self._check()
        return self.data.get(key)

    async def set(self, key, value, ex=None, nx=False):
        self._check()
        if nx and key in self.data:
            return None
        self.data[key] = value
        return True

    async def mget(self, keys):
        self._check()
        self.reads += 1
        return [self.data.get(k) for k in keys]

    async def delete(self, key):
        self._check()
        self.data.pop(key, None)


@pytest.fixture
def store(monkeypatch):
    fake = _Store()

    async def _client():
        return fake

    monkeypatch.setattr("skills.manager._get_redis", _client)
    monkeypatch.setattr(state_sync, "SKILL_STATE_CACHE_TTL_S", 0.0)
    return fake


def _worker(*skills: tuple[str, list[str]]) -> SkillManager:
    registry = SkillRegistry()
    for name, dependencies in skills or (("alpha", []),):
        registry.register_declarative(
            SkillManifest(
                name=name,
                version="1.0.0",
                description=name,
                dependencies=dependencies,
                config={"depth": SkillConfigField(type="int", default=1)},
            )
        )
    return SkillManager(registry=registry)


def _enabled(manager: SkillManager, name: str) -> bool:
    return manager.registry.get(name).enabled


@pytest.mark.asyncio
async def test_a_change_on_one_worker_is_what_another_answers(store):
    first, second = _worker(), _worker()
    await second.refresh_state()

    await first.set_enabled("alpha", True)
    await first.set_config("alpha", {"depth": 7})
    await second.refresh_state()

    assert _enabled(second, "alpha")
    assert second.registry.get("alpha").config == {"depth": 7}

    await first.set_enabled("alpha", False)
    await second.refresh_state()

    assert not _enabled(second, "alpha")


@pytest.mark.asyncio
async def test_the_store_is_read_once_for_all_skills_within_the_ttl(store, monkeypatch):
    monkeypatch.setattr(state_sync, "SKILL_STATE_CACHE_TTL_S", 60.0)
    manager = _worker(("alpha", []), ("beta", []))

    await manager.refresh_state()
    await manager.refresh_state()

    assert store.reads == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("order", [("top", "middle", "base"), ("base", "middle", "top")], ids=["reverse", "forward"])
async def test_restart_enables_every_skill_whose_dependencies_are_enabled(store, order):
    dependencies = {"base": [], "middle": ["base"], "top": ["middle"]}
    for name in order:
        store.data[f"skills:enabled:{name}"] = "true"
    manager = _worker(*((name, dependencies[name]) for name in order))

    await manager.refresh_state()

    assert all(_enabled(manager, name) for name in order)


@pytest.mark.asyncio
async def test_a_refused_restore_is_logged_once_with_skill_and_reason(store, caplog):
    store.data["skills:enabled:top"] = "true"
    store.data["skills:enabled:left"] = "true"
    store.data["skills:enabled:right"] = "true"
    manager = _worker(("base", []), ("top", ["base"]), ("left", ["right"]), ("right", ["left"]))

    with caplog.at_level(logging.WARNING, logger="skills.state_sync"):
        await manager.refresh_state()
        await manager.refresh_state()

    refusals = [r.getMessage() for r in caplog.records if "was refused" in r.getMessage()]
    assert len(refusals) == 3
    assert any("top" in message and "base" in message for message in refusals)
    assert not any(_enabled(manager, name) for name in ("top", "left", "right"))


@pytest.mark.asyncio
async def test_a_dependency_disabled_elsewhere_switches_the_dependant_off(store):
    skills = (("base", []), ("top", ["base"]))
    first, second = _worker(*skills), _worker(*skills)
    await first.set_enabled("base", True)
    await first.set_enabled("top", True)
    await second.refresh_state()

    await first.set_enabled("base", False)
    await second.refresh_state()

    assert not _enabled(second, "top")


@pytest.mark.asyncio
async def test_an_unreadable_store_keeps_the_last_state_and_says_so_once(store, caplog):
    manager, other = _worker(), _worker()
    await manager.set_enabled("alpha", True)
    await manager.set_enabled("alpha", False)
    await other.set_enabled("alpha", True)
    store.down = True

    with caplog.at_level(logging.WARNING, logger="skills.state_sync"):
        await manager.refresh_state()
        await manager.refresh_state()

    assert not _enabled(manager, "alpha")
    assert len([r for r in caplog.records if "unreadable" in r.getMessage()]) == 1


@pytest.mark.asyncio
async def test_a_change_the_store_does_not_take_is_undone(store):
    manager = _worker()
    store.down = True

    enabled = await manager.set_enabled("alpha", True)
    automatic = await manager.auto_enable("alpha")

    assert enabled["not_saved"] and automatic["not_saved"]
    assert not _enabled(manager, "alpha")


@pytest.mark.asyncio
async def test_a_recorded_disable_stands_against_an_automatic_enable(store):
    first, second = _worker(), _worker()
    await first.set_enabled("alpha", True)
    await first.set_enabled("alpha", False)

    result = await second.auto_enable("alpha")

    assert not result["success"]
    assert not _enabled(second, "alpha")


@pytest.mark.asyncio
async def test_the_api_answers_from_the_stored_state(store, monkeypatch):
    import api.skills as skills_api

    first, second = _worker(), _worker()
    monkeypatch.setattr(skills_api, "get_skill_manager", lambda: second)
    overrides = {
        skills_api.get_current_user: lambda: {"username": "root", "role": "admin"},
        skills_api.check_admin_permission: lambda: True,
    }
    client = behaviour_client(build_app(skills_api.router, "/api/skills", overrides))
    await first.set_enabled("alpha", True)

    listed = await asyncio.to_thread(client.get, "/api/skills/", params={"enabled_only": True})

    assert listed.status_code == 200 and "alpha" in listed.text
    store.down = True
    refused = await asyncio.to_thread(client.post, "/api/skills/alpha/disable")
    assert refused.status_code == 503
    assert _enabled(second, "alpha")


@pytest.mark.asyncio
async def test_a_flag_that_was_removed_no_longer_holds_on_another_worker(store):
    worker = _worker()
    store.data["skills:enabled:alpha"] = "true"
    await worker.refresh_state()
    assert _enabled(worker, "alpha")

    del store.data["skills:enabled:alpha"]
    await worker.refresh_state()

    assert not _enabled(worker, "alpha")


@pytest.mark.asyncio
async def test_a_lost_disable_switches_nothing_on(store):
    worker = _worker()
    worker._registry.enable_skill("alpha")
    store.data["skills:enabled:alpha"] = "false"
    await worker.refresh_state()

    del store.data["skills:enabled:alpha"]
    await worker.refresh_state()

    assert not _enabled(worker, "alpha")


@pytest.mark.asyncio
async def test_undoing_several_skills_leaves_all_of_them_off(store):
    """Enabling the second reads the first one's new flag; the undo of both must still hold afterwards."""
    manager = _worker(("alpha", []), ("beta", []))
    for name in ("alpha", "beta"):
        await manager.set_enabled(name, True)

    for name in ("alpha", "beta"):
        assert await manager.restore_enabled(name, None, False)
    await manager.refresh_state()

    assert not _enabled(manager, "alpha") and not _enabled(manager, "beta")
    assert not [key for key in store.data if key.startswith("skills:enabled:")]


@pytest.mark.asyncio
async def test_a_refresh_never_ends_with_a_known_stale_state(store, monkeypatch):
    manager = _worker(("alpha", []), ("beta", []))
    store.data["skills:enabled:alpha"] = "true"  # another worker's change
    read, writes = store.mget, []

    async def _write_lands_during_every_read(keys):
        values = await read(keys)
        writes.append(asyncio.create_task(manager.persist_skill_config("beta", {"depth": 2})))
        await asyncio.sleep(0)
        return values

    monkeypatch.setattr(store, "mget", _write_lands_during_every_read)

    await manager.refresh_state()

    assert _enabled(manager, "alpha")
    assert store.reads == 2
    await asyncio.gather(*writes)


@pytest.mark.asyncio
async def test_an_automatic_enable_of_a_recorded_enabled_skill_writes_nothing(store, monkeypatch):
    first, second = _worker(), _worker()
    await first.set_enabled("alpha", True)
    generation = second._state._generation

    async def _no_write(*_args, **_kwargs):
        raise AssertionError("a recorded flag was written again")

    monkeypatch.setattr(store, "set", _no_write)

    result = await second.auto_enable("alpha")

    assert result["success"]
    assert _enabled(second, "alpha")
    assert second._state._generation == generation


@pytest.mark.asyncio
async def test_a_disable_landing_during_an_automatic_enable_stands(store, monkeypatch):
    manager = _worker()
    read = store.get

    async def _disabled_right_after_the_first_read(key):
        value = await read(key)
        store.data[key] = "false"
        return value

    monkeypatch.setattr(store, "get", _disabled_right_after_the_first_read)

    result = await manager.auto_enable("alpha")

    assert not result["success"]
    assert store.data["skills:enabled:alpha"] == "false"
    assert not _enabled(manager, "alpha")


@pytest.mark.asyncio
async def test_a_skill_is_switched_on_only_after_the_store_took_it(store, monkeypatch):
    manager = _worker()
    skill = manager.registry.get("alpha")
    status, seen = skill.status, []

    async def _refusing_set(*_args, **_kwargs):
        seen.append(skill.enabled)
        raise ConnectionError("read only")

    monkeypatch.setattr(store, "set", _refusing_set)

    result = await manager.set_enabled("alpha", True)

    assert result["not_saved"]
    assert seen == [False]
    assert skill.status == status


@pytest.mark.asyncio
async def test_a_write_that_does_not_answer_is_not_saved_and_frees_the_lock(store, monkeypatch):
    monkeypatch.setattr(state_sync, "SKILL_STATE_WRITE_TIMEOUT_S", 0.01)
    manager = _worker()

    async def _never_answers(*_args, **_kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(store, "set", _never_answers)

    result = await manager.set_enabled("alpha", True)

    assert result["not_saved"]
    assert not _enabled(manager, "alpha")
    assert not manager._state._write_lock.locked()


@pytest.mark.asyncio
async def test_a_write_without_a_client_is_logged(store, monkeypatch, caplog):
    async def _no_client():
        return None

    monkeypatch.setattr("skills.manager._get_redis", _no_client)
    manager = _worker()

    with caplog.at_level(logging.WARNING, logger="skills.state_sync"):
        saved = await manager.persist_skill_enabled("alpha", False)

    assert not saved
    assert any("alpha not written" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_a_skill_registered_again_gets_its_stored_config(store):
    manifest = _worker().registry.get("alpha").get_manifest()
    registry = SkillRegistry()
    registry.register_declarative(manifest, source="hub")
    manager = SkillManager(registry=registry)
    await manager.set_config("alpha", {"depth": 7})
    await manager.refresh_state()

    # a higher-trust source replaces the instance (#11141)
    assert registry.register_declarative(manifest.model_copy(update={"version": "2.0.0"}), source="builtin")
    await manager.refresh_state()

    assert manager.registry.get("alpha").config == {"depth": 7}
