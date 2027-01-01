# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A package is on only while its parent is, on every worker, and refusals are answered (#23843)."""

import asyncio
import io
import json
import zipfile
from contextlib import nullcontext
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException, UploadFile
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import plugin_enable_state as pes
from api import plugins as routes
from autobot_shared.plugin_sdk import BasePlugin, PluginLoader
from autobot_shared.plugin_sdk.base import PluginManifest, PluginRegistry, PluginStatus
from autobot_shared.plugin_sdk.package_order import switch_off, switch_off_orphans
from plugin_install import _read_manifest, install_from_zip
from plugin_refusals import discovery_listing
from testkit.sqlite_file_db import file_db_url
from user_management.models.base import Base
from user_management.models.plugin_enable_state import PluginEnableState

ADMIN = {"id": "u-root", "username": "root"}
FAMILY = {"parent": "base", "child": "parent", "grandchild": "child"}


class _Package(BasePlugin):
    async def initialize(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass


class _StuckPackage(_Package):
    async def disable(self) -> None:
        raise RuntimeError("stuck")


def _fields(name: str, extends: str = "base", **more) -> dict:
    base = {"name": name, "version": "1.0.0", "display_name": name, "description": name, "author": "mrveiss"}
    return {**base, "entry_point": f"{name}.main", "extends": extends, **more}


def _rewrite(root, name: str, **more) -> None:
    (root / name / "plugin.json").write_text(json.dumps(_fields(name, **more)), encoding="utf-8")


def _worker(status: PluginStatus = PluginStatus.ENABLED) -> dict:
    """One worker's loaded packages."""
    loaded = {name: _Package(PluginManifest(**_fields(name, extends))) for name, extends in FAMILY.items()}
    for plugin in loaded.values():
        plugin.status = status
    return loaded


def _on(worker: dict) -> list[str]:
    return sorted(name for name, plugin in worker.items() if plugin.status == PluginStatus.ENABLED)


@pytest.fixture
def disk(tmp_path):
    root = tmp_path / "plugins"
    for name, extends in FAMILY.items():
        (root / name).mkdir(parents=True)
        (root / name / "plugin.json").write_text(json.dumps(_fields(name, extends)), encoding="utf-8")
    return root


@pytest_asyncio.fixture
async def factory(tmp_path):
    engine = create_async_engine(file_db_url(tmp_path))  # canonical: ignore py-adhoc-db-engine
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=[PluginEnableState.__table__])
    yield async_sessionmaker(engine, expire_on_commit=False)  # canonical: ignore py-adhoc-db-engine
    await engine.dispose()


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    async def audit(*args, **kwargs):
        return True

    monkeypatch.setattr(pes, "audit_log", audit)
    monkeypatch.setattr(pes, "PLUGIN_ENABLE_CACHE_TTL_S", 0.0)  # every read is fresh
    pes.clear_disabled_in_this_process()
    pes.reset_activity_refresher()


async def _all_enabled(factory) -> pes.PluginEnableStore:
    store = pes.PluginEnableStore(factory)
    await store.put([(name, True, pes.SOURCE_ADMIN, "u") for name in FAMILY])
    return store


@pytest.mark.asyncio
async def test_disabling_a_parent_switches_the_children_off_and_enabling_brings_them_back(
    factory, disk, monkeypatch
) -> None:
    store = await _all_enabled(factory)
    loaded = _worker()
    monkeypatch.setattr(PluginRegistry, "_plugins", loaded)

    await pes.decide_plugin_enabled("parent", False, ADMIN, PluginLoader([disk]), store)

    assert _on(loaded) == []
    assert await store.enabled_names() == {"child", "grandchild"}  # their own decisions are not rewritten

    await pes.decide_plugin_enabled("parent", True, ADMIN, PluginLoader([disk]), store)

    assert _on(loaded) == ["child", "grandchild", "parent"]


@pytest.mark.asyncio
async def test_a_second_worker_follows_through_sync(factory, disk, monkeypatch) -> None:
    store = await _all_enabled(factory)
    other = _worker()
    await store.put([("parent", False, pes.SOURCE_ADMIN, "u")])
    monkeypatch.setattr(PluginRegistry, "_plugins", other)

    await pes.sync_plugin_status(store)
    assert _on(other) == []

    await store.put([("parent", True, pes.SOURCE_ADMIN, "u")])
    await pes.sync_plugin_status(store)
    assert _on(other) == ["child", "grandchild", "parent"]


@pytest.mark.asyncio
async def test_a_child_stays_off_when_the_parent_is_unknown_or_the_table_unreadable(monkeypatch) -> None:
    def broken():
        raise RuntimeError("database down")

    loaded = _worker()
    del loaded["parent"]
    monkeypatch.setattr(PluginRegistry, "_plugins", loaded)

    await pes.sync_plugin_status(pes.PluginEnableStore(broken))

    assert _on(loaded) == []


@pytest.mark.asyncio
async def test_a_child_of_a_disabled_parent_is_not_enabled_and_the_reason_is_answered(factory, disk) -> None:
    store = pes.PluginEnableStore(factory)
    await store.put([("child", False, pes.SOURCE_ADMIN, "u")])

    with pytest.raises(HTTPException) as refused:
        await pes.decide_plugin_enabled("child", True, ADMIN, PluginLoader([disk]), store)

    assert (refused.value.status_code, refused.value.detail) == (
        409,
        "Plugin child is refused: parent 'parent' is disabled",
    )
    assert await store.enabled_names() == set()
    assert (await _held(disk, store))["child"] == "parent 'parent' is disabled"


@pytest.mark.asyncio
async def test_a_disable_is_never_refused_because_of_children(factory, disk, monkeypatch) -> None:
    store = await _all_enabled(factory)
    loaded = _worker()
    loaded["child"] = _StuckPackage(loaded["child"].manifest)
    loaded["child"].status = PluginStatus.ENABLED
    monkeypatch.setattr(PluginRegistry, "_plugins", loaded)

    await pes.decide_plugin_enabled("parent", False, ADMIN, PluginLoader([disk]), store)

    assert _on(loaded) == []


@pytest.mark.asyncio
async def test_loading_a_child_whose_parent_is_not_loaded_answers_409(factory, disk, monkeypatch) -> None:
    store = await _all_enabled(factory)
    monkeypatch.setattr(PluginRegistry, "_plugins", {})

    with pytest.raises(HTTPException) as refused:
        await pes.require_enabled("child", store, loader=PluginLoader([disk]))

    assert refused.value.status_code == 409
    assert "parent 'parent' is not loaded" in refused.value.detail


@pytest.mark.asyncio
async def test_loading_a_refused_manifest_answers_409_with_the_reason(disk, monkeypatch) -> None:
    _rewrite(disk, "parent", level="app")
    monkeypatch.setattr(routes, "get_plugin_loader", lambda: PluginLoader([disk]))

    with pytest.raises(HTTPException) as refused:
        await routes.load_plugin(plugin_name="parent", config=None, admin_check=True)

    assert refused.value.status_code == 409
    assert "level: Input should be 'module', 'extension' or 'plugin'" in refused.value.detail


@pytest.mark.asyncio
async def test_the_discover_route_answers_with_its_count_and_the_refused_list(factory, disk, monkeypatch) -> None:
    """Through the real route and its response model: a model that rejects the integer count answers 500."""
    _rewrite(disk, "parent", level="app")
    monkeypatch.setattr(routes, "get_plugin_loader", lambda: PluginLoader([disk]))
    monkeypatch.setattr(routes, "PluginEnableStore", lambda: pes.PluginEnableStore(factory))
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[routes.check_admin_permission] = lambda: True

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/plugins/discover")

    body = response.json()
    assert (response.status_code, body["count"]) == (200, 2)
    assert sorted(m["name"] for m in body["discovered"]) == ["child", "grandchild"]
    assert [entry["name"] for entry in body["refused"]] == ["child", "grandchild", "parent"]


async def _held(disk, store) -> dict:
    listing = await discovery_listing(PluginLoader([disk]), store)
    return {entry.name: entry.reason for entry in listing.refused}


@pytest.mark.asyncio
async def test_discover_gives_a_reason_for_every_package_held_back(factory, disk, monkeypatch) -> None:
    (disk / "user").mkdir()
    _rewrite(disk, "user", dependencies=["parent"])
    store = await _all_enabled(factory)
    await store.put([("user", True, pes.SOURCE_ADMIN, "u")])
    monkeypatch.setattr(PluginRegistry, "_plugins", {})

    assert await _held(disk, store) == {  # enabled, but nothing they require is loaded here
        "child": "parent 'parent' is not loaded",
        "grandchild": "parent 'child' is not loaded",
        "user": "dependency 'parent' is not loaded",
    }

    await store.put([("parent", False, pes.SOURCE_ADMIN, "u")])
    assert (await _held(disk, store))["user"] == "dependency 'parent' is disabled"

    await store.put([("parent", True, pes.SOURCE_ADMIN, "u")])
    monkeypatch.setattr(PluginRegistry, "_plugins", _worker())
    assert await _held(disk, store) == {}


@pytest.mark.asyncio
async def test_a_parent_whose_disable_raises_is_off_and_its_children_follow(factory, disk, monkeypatch) -> None:
    store = await _all_enabled(factory)
    loaded = _worker()
    loaded["parent"] = _StuckPackage(loaded["parent"].manifest)
    loaded["parent"].status = PluginStatus.ENABLED
    monkeypatch.setattr(PluginRegistry, "_plugins", loaded)

    await pes.decide_plugin_enabled("parent", False, ADMIN, PluginLoader([disk]), store)
    assert _on(loaded) == []

    loaded["parent"].status = PluginStatus.ENABLED  # a second worker meets the same plugin through the sync
    loaded["child"].status = loaded["grandchild"].status = PluginStatus.ENABLED
    await pes.sync_plugin_status(store)
    assert _on(loaded) == []


@pytest.mark.asyncio
async def test_one_plugin_that_raises_does_not_stop_the_sync_for_the_others(factory, monkeypatch) -> None:
    class _WontStart(_Package):
        async def enable(self) -> None:
            raise RuntimeError("cannot start")

    loaded = {
        "first": _WontStart(PluginManifest(**_fields("first"))),
        "second": _Package(PluginManifest(**_fields("second"))),
    }
    for plugin in loaded.values():
        plugin.status = PluginStatus.DISABLED
    store = pes.PluginEnableStore(factory)
    await store.put([(name, True, pes.SOURCE_ADMIN, "u") for name in loaded])
    monkeypatch.setattr(PluginRegistry, "_plugins", loaded)

    await pes.sync_plugin_status(store)

    assert _on(loaded) == ["second"]


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["re-entrant", "concurrent"])
async def test_a_childs_disable_runs_once(monkeypatch, how) -> None:
    calls = []

    class _Slow(_Package):
        async def disable(self) -> None:
            calls.append(self.manifest.name)
            if how == "re-entrant":
                await switch_off_orphans(loaded)  # what a disable() that dispatches a hook reaches
            await asyncio.sleep(0)
            await super().disable()

    loaded = _worker()
    del loaded["grandchild"]
    loaded["child"] = _Slow(loaded["child"].manifest)
    loaded["child"].status = PluginStatus.ENABLED
    loaded["parent"].status = PluginStatus.DISABLED

    if how == "concurrent":
        await asyncio.gather(switch_off_orphans(loaded), switch_off_orphans(loaded))
    else:
        await switch_off_orphans(loaded)

    assert calls == ["child"] and _on(loaded) == []


@pytest.mark.asyncio
async def test_a_load_whose_parent_is_switched_off_meanwhile_is_undone(monkeypatch) -> None:
    loaded = _worker()

    class _SwitchesParentOff(_Package):
        async def enable(self) -> None:
            await loaded["parent"].disable()
            await super().enable()

    child = _SwitchesParentOff(loaded["child"].manifest)
    loaded["child"] = child
    loader = MagicMock(load_plugin=AsyncMock(return_value=child), unload_plugin=AsyncMock())
    loader.discover_plugins.return_value = [child.manifest]
    monkeypatch.setattr(PluginRegistry, "_plugins", loaded)
    monkeypatch.setattr(routes, "get_plugin_loader", lambda: loader)
    monkeypatch.setattr(routes, "require_enabled", AsyncMock())

    with pytest.raises(HTTPException) as refused:
        await routes.load_plugin(plugin_name="child", config=None, admin_check=True)

    assert refused.value.status_code == 409
    loader.unload_plugin.assert_awaited_once_with("child")


@pytest.mark.asyncio
async def test_install_refuses_an_unsupported_base_version_with_400(tmp_path) -> None:
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("plugin.json", json.dumps(_fields("too-new", base_version="9.0")))
    archive.seek(0)

    with pytest.raises(HTTPException) as refused:
        await install_from_zip(UploadFile(archive, filename="too-new.zip"))

    assert refused.value.status_code == 400
    assert "base contract version 9.0" in refused.value.detail


@pytest.mark.asyncio
async def test_children_follow_while_the_parents_disable_is_still_running(monkeypatch) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    class _Held(_Package):
        async def disable(self) -> None:
            started.set()
            await release.wait()
            await super().disable()

    loaded = _worker()
    loaded["parent"] = _Held(loaded["parent"].manifest)
    loaded["parent"].status = PluginStatus.ENABLED

    first = asyncio.create_task(switch_off(loaded["parent"]))
    await started.wait()
    assert await switch_off(loaded["parent"]) is True  # a second caller does not wait
    await switch_off_orphans(loaded)

    assert _on(loaded) == []
    release.set()
    assert await first is True


@pytest.mark.asyncio
@pytest.mark.parametrize("kind, told", [(_Package, False), (_StuckPackage, True)])
async def test_the_admin_is_told_when_the_plugins_own_disable_failed(factory, disk, monkeypatch, kind, told) -> None:
    store = await _all_enabled(factory)
    loaded = _worker()
    loaded["parent"] = kind(loaded["parent"].manifest)
    loaded["parent"].status = PluginStatus.ENABLED
    monkeypatch.setattr(PluginRegistry, "_plugins", loaded)
    monkeypatch.setattr(routes, "get_plugin_loader", lambda: PluginLoader([disk]))
    monkeypatch.setattr(pes, "PluginEnableStore", lambda: store)

    answer = await routes.disable_plugin(plugin_name="parent", admin_check=True, user=ADMIN)

    failed = "its own shutdown step failed; restart the backend to release what it holds"
    assert (failed in answer["message"]) is told
    assert "stuck" not in answer["message"]
    assert _on(loaded) == []


@pytest.mark.parametrize(
    "written, detail",
    [
        (b"{not json", "plugin.json is not valid JSON (line 1, column 2)"),
        (b"\xff\xfe not utf-8", "plugin.json could not be read as a manifest"),
        (b'["a list"]', "plugin.json could not be read as a manifest"),
    ],
)
def test_install_answers_an_unreadable_manifest_without_exception_text(tmp_path, written, detail) -> None:
    (tmp_path / "plugin.json").write_bytes(written)

    with pytest.raises(HTTPException) as refused:
        _read_manifest(tmp_path)

    assert (refused.value.status_code, refused.value.detail) == (400, detail)


def test_install_names_at_most_ten_bad_fields_and_echoes_no_value(tmp_path) -> None:
    owns = {f"{'k' * 200}{number}": "s3cret-value" for number in range(12)}
    (tmp_path / "plugin.json").write_text(json.dumps(_fields("wrong", owns=owns)), encoding="utf-8")

    with pytest.raises(HTTPException) as refused:
        _read_manifest(tmp_path)

    detail = refused.value.detail
    assert detail.startswith("Invalid plugin manifest: owns.")
    assert detail.count("; ") == 9
    assert "s3cret-value" not in detail and "k" * 81 not in detail


@pytest.mark.asyncio
async def test_install_answers_a_broken_archive_with_a_fixed_message() -> None:
    upload = UploadFile(io.BytesIO(b"not an archive"), filename="broken.zip")

    with pytest.raises(HTTPException) as refused:
        await install_from_zip(upload)

    assert (refused.value.status_code, refused.value.detail) == (400, "Not a valid ZIP archive")


def _rivals(tmp_path) -> PluginLoader:
    for name in ("one", "two"):
        (tmp_path / "rivals" / name).mkdir(parents=True)
        fields = _fields(name, owns={"routes": ["/shared"]})
        (tmp_path / "rivals" / name / "plugin.json").write_text(json.dumps(fields), encoding="utf-8")
    return PluginLoader([tmp_path / "rivals"])


@pytest.mark.asyncio
async def test_enabling_or_loading_a_second_claimant_answers_409_until_the_first_is_disabled(
    factory, tmp_path, monkeypatch
) -> None:
    loader = _rivals(tmp_path)
    store = pes.PluginEnableStore(factory)
    running = {"one": _Package(PluginManifest(**_fields("one", owns={"routes": ["/shared"]})))}
    running["one"].status = PluginStatus.ENABLED
    monkeypatch.setattr(PluginRegistry, "_plugins", running)
    await store.put([("one", True, pes.SOURCE_ADMIN, "u")])
    reason = "Plugin two is refused: claims the routes entry '/shared', also claimed by 'one'"

    with pytest.raises(HTTPException) as refused:
        await pes.decide_plugin_enabled("two", True, ADMIN, loader, store)
    assert (refused.value.status_code, refused.value.detail) == (409, reason)
    assert _on(running) == ["one"]

    await pes.decide_plugin_enabled("one", False, ADMIN, loader, store)
    await pes.decide_plugin_enabled("two", True, ADMIN, loader, store)
    await pes.require_enabled("two", store, loader=loader)  # loadable without a restart

    assert await store.enabled_names() == {"two"}


@pytest.mark.asyncio
async def test_two_claimants_enabled_on_disk_answer_409_at_load_and_are_listed(factory, tmp_path, monkeypatch) -> None:
    loader = _rivals(tmp_path)
    store = pes.PluginEnableStore(factory)
    await store.put([(name, True, pes.SOURCE_ADMIN, "u") for name in ("one", "two")])
    monkeypatch.setattr(PluginRegistry, "_plugins", {})

    with pytest.raises(HTTPException) as refused:
        await pes.require_enabled("one", store, loader=loader)

    assert refused.value.status_code == 409
    assert sorted(entry.name for entry in (await discovery_listing(loader, store)).refused) == ["one", "two"]


@pytest.mark.asyncio
async def test_a_second_worker_switches_the_old_claimant_off_before_the_new_one_on(factory, monkeypatch) -> None:
    events = []

    class _Records(_Package):
        async def enable(self) -> None:
            events.append(("on", self.manifest.name))
            await super().enable()

        async def disable(self) -> None:
            events.append(("off", self.manifest.name))
            await super().disable()

    loaded = {name: _Records(PluginManifest(**_fields(name))) for name in ("a-new", "z-old")}
    loaded["a-new"].status, loaded["z-old"].status = PluginStatus.DISABLED, PluginStatus.ENABLED
    store = pes.PluginEnableStore(factory)
    await store.put([("a-new", True, pes.SOURCE_ADMIN, "u"), ("z-old", False, pes.SOURCE_ADMIN, "u")])
    monkeypatch.setattr(PluginRegistry, "_plugins", loaded)

    await pes.sync_plugin_status(store)

    assert events == [("off", "z-old"), ("on", "a-new")]


class _Raced(pes.PluginEnableStore):
    """A store where something happens between one worker's write of an enable and its next read."""

    def __init__(self, factory, after_enable) -> None:
        super().__init__(factory)
        self._after_enable = after_enable

    async def put(self, rows, content_sha256=None) -> None:
        await super().put(rows, content_sha256)
        if rows[0][1]:
            await self._after_enable(self)


def _audits(monkeypatch) -> list:
    written = []

    async def audit(action, **kwargs):
        written.append((action, kwargs["details"]))
        return True

    monkeypatch.setattr(pes, "audit_log", audit)
    return written


@pytest.mark.asyncio
async def test_an_enable_is_taken_back_when_another_worker_enabled_a_rival(factory, tmp_path, monkeypatch) -> None:
    async def rival_writes(store) -> None:
        await pes.PluginEnableStore(factory).put([("one", True, pes.SOURCE_ADMIN, "u")])

    loader, written = _rivals(tmp_path), _audits(monkeypatch)
    monkeypatch.setattr(PluginRegistry, "_plugins", {})

    with pytest.raises(HTTPException) as refused:
        await pes.decide_plugin_enabled("two", True, ADMIN, loader, _Raced(factory, rival_writes))

    assert refused.value.status_code == 409 and "also claimed by 'one'" in refused.value.detail
    assert await pes.PluginEnableStore(factory).enabled_names() == {"one"}
    assert [action for action, _ in written] == [pes.AuditAction.PLUGIN_ENABLE, pes.AuditAction.PLUGIN_DISABLE]
    assert written[-1][1]["taken_back"] == "shared claim"


@pytest.mark.asyncio
async def test_two_workers_enabling_rivals_at_once_never_leave_both_on(factory, tmp_path, monkeypatch) -> None:
    arrived, both = [], asyncio.Event()

    async def wait_for_the_other(store) -> None:
        arrived.append(store)
        if len(arrived) == 2:
            both.set()
        await asyncio.wait_for(both.wait(), 5)

    loader = _rivals(tmp_path)
    monkeypatch.setattr(PluginRegistry, "_plugins", {})
    monkeypatch.setattr(pes, "_claims_lock", nullcontext())  # two processes do not share it

    answers = await asyncio.gather(
        *(
            pes.decide_plugin_enabled(name, True, ADMIN, loader, _Raced(factory, wait_for_the_other))
            for name in ("one", "two")
        ),
        return_exceptions=True,
    )

    assert len(await pes.PluginEnableStore(factory).enabled_names()) <= 1
    assert any(isinstance(answer, HTTPException) and answer.status_code == 409 for answer in answers)


@pytest.mark.asyncio
async def test_a_shared_claim_that_cannot_be_checked_answers_503_and_blames_nobody(
    factory, tmp_path, monkeypatch
) -> None:
    class _Unreadable(pes.PluginEnableStore):
        async def enabled_names(self) -> set[str]:
            raise RuntimeError("database down")

        async def is_enabled(self, plugin_name: str) -> bool:
            return True

    loader, store = _rivals(tmp_path), _Unreadable(factory)
    monkeypatch.setattr(PluginRegistry, "_plugins", {})
    detail = "Plugin two: the claim cannot be checked right now, try again"

    for call in (
        pes.decide_plugin_enabled("two", True, ADMIN, loader, store),
        pes.require_enabled("two", store, loader),
    ):
        with pytest.raises(HTTPException) as refused:
            await call
        assert (refused.value.status_code, refused.value.detail) == (503, detail)

    assert await pes.PluginEnableStore(factory).enabled_names() == set()
    listed = (await discovery_listing(loader, store)).refused
    assert {entry.reason for entry in listed} == {"the claim cannot be checked right now, try again"}
