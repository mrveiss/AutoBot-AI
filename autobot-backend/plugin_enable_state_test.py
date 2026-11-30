# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every worker follows an admin's plugin decision within the cache TTL; an enable records the files (#21944, #21926).

Two workers are two plugin registries (each with its own plugin instances) over one real ``plugin_enable_state``
table (SQLite). The only fake is the audit sink, which models ``audit_log``: awaited, True when committed.
"""

import asyncio
import contextlib

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

import plugin_enable_state as pes
from autobot_shared.plugin_attribution import scope_for
from autobot_shared.plugin_sdk import PluginLoader
from autobot_shared.plugin_sdk.base import BasePlugin, PluginManifest, PluginRegistry, PluginStatus
from autobot_shared.plugin_sdk.hooks import HookRegistry, set_activity_refresher
from autobot_shared.tool_sdk.base import BaseTool, ToolMetadata, ToolPermission, ToolResult
from autobot_shared.tool_sdk.registry import ToolNotFoundError, ToolSDKRegistry
from plugin_content_checksum import content_checksum
from user_management.models.base import Base
from user_management.models.plugin_enable_state import PluginEnableState

NAME = "xworker_sync"
HOOK = "xworker_hook"
TTL = 0.2
ADMIN = {"id": "u-root", "username": "root"}


def _write(path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


class _Plugin(BasePlugin):
    async def initialize(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass


class _Tool(BaseTool):
    metadata = ToolMetadata(name="xworker_tool", description="fx", permission=ToolPermission.PUBLIC)
    input_schema = {"type": "object", "properties": {}, "required": []}

    async def execute(self, validated_input):
        return ToolResult(success=True, data="ran")


def _plugin(status: PluginStatus) -> BasePlugin:
    manifest = PluginManifest(
        name=NAME, version="1.0.0", display_name="X", description="x", author="mrveiss", entry_point=NAME
    )
    plugin = _Plugin(manifest)
    plugin.status = status
    return plugin


@pytest_asyncio.fixture
async def factory():
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)  # canonical: ignore py-adhoc-db-engine
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=[PluginEnableState.__table__])
    yield async_sessionmaker(engine, expire_on_commit=False)  # canonical: ignore py-adhoc-db-engine
    await engine.dispose()


@pytest.fixture
def tools():
    registry = ToolSDKRegistry()
    with scope_for(NAME):
        registry.register(_Tool)
    return registry


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    sink_calls: list = []

    async def audit(*args, **kwargs):
        sink_calls.append(kwargs)
        return True

    monkeypatch.setattr(pes, "audit_log", audit)
    monkeypatch.setattr(pes, "PLUGIN_ENABLE_CACHE_TTL_S", TTL)
    pes.clear_disabled_in_this_process()
    HookRegistry().register_hook(HOOK, lambda: "ran", NAME)
    yield
    HookRegistry().unregister_plugin(NAME)
    set_activity_refresher(None)


@contextlib.contextmanager
def _as_worker(monkeypatch, registry: dict, store: pes.PluginEnableStore):
    """Run as one worker: its own plugin registry, and dispatch reading the table through its own store."""
    monkeypatch.setattr(PluginRegistry, "_plugins", registry)
    set_activity_refresher(lambda: pes.sync_plugin_status(store))
    yield


async def _dispatch(tools: ToolSDKRegistry) -> tuple[list, bool]:
    """What this worker runs now: the hook's results and whether the tool is reachable."""
    hooks = await HookRegistry().call_hook(HOOK)
    try:
        await tools.execute("xworker_tool", {}, ToolPermission.PUBLIC)
    except ToolNotFoundError:
        return hooks, False
    return hooks, True


def _other_process_wrote(generation: int, monkeypatch) -> None:
    """The write generation is per process; a decision made in another worker process never bumps this one."""
    monkeypatch.setattr(pes, "_write_generation", generation)


@pytest.mark.asyncio
async def test_a_disable_on_one_worker_silences_hooks_and_tools_on_the_other_within_the_ttl(
    factory, tools, monkeypatch
):
    store_a, store_b = pes.PluginEnableStore(factory), pes.PluginEnableStore(factory)
    await store_a.put([(NAME, True, pes.SOURCE_ADMIN, "u")])
    worker_a, worker_b = {NAME: _plugin(PluginStatus.ENABLED)}, {NAME: _plugin(PluginStatus.ENABLED)}
    with _as_worker(monkeypatch, worker_b, store_b):
        assert await _dispatch(tools) == (["ran"], True)  # primes the worker's read of the table
    generation = pes._write_generation
    with _as_worker(monkeypatch, worker_a, store_a):
        await pes.decide_plugin_enabled(NAME, False, ADMIN, PluginLoader([]), store_a)
    assert worker_a[NAME].status == PluginStatus.DISABLED
    _other_process_wrote(generation, monkeypatch)
    with _as_worker(monkeypatch, worker_b, store_b):
        assert await _dispatch(tools) == (["ran"], True), "inside the TTL the worker still serves its last read"
        await asyncio.sleep(TTL + 0.1)
        assert await _dispatch(tools) == ([], False)
    assert worker_b[NAME].status == PluginStatus.DISABLED


@pytest.mark.asyncio
async def test_an_enable_on_one_worker_activates_the_loaded_plugin_on_the_other(factory, tools, monkeypatch):
    store_a, store_b = pes.PluginEnableStore(factory), pes.PluginEnableStore(factory)
    await store_a.put([(NAME, False, pes.SOURCE_ADMIN, "u")])
    worker_a, worker_b = {NAME: _plugin(PluginStatus.DISABLED)}, {NAME: _plugin(PluginStatus.DISABLED)}
    with _as_worker(monkeypatch, worker_b, store_b):
        assert await _dispatch(tools) == ([], False)
    generation = pes._write_generation
    with _as_worker(monkeypatch, worker_a, store_a):
        await pes.decide_plugin_enabled(NAME, True, ADMIN, PluginLoader([]), store_a)
    _other_process_wrote(generation, monkeypatch)
    await asyncio.sleep(TTL + 0.1)
    with _as_worker(monkeypatch, worker_b, store_b):
        assert await _dispatch(tools) == (["ran"], True)
    assert worker_b[NAME].status == PluginStatus.ENABLED


@pytest.mark.asyncio
async def test_a_local_decision_applies_at_once_and_a_stale_read_never_undoes_it(factory, tools, monkeypatch):
    store = pes.PluginEnableStore(factory)
    await store.put([(NAME, True, pes.SOURCE_ADMIN, "u")])
    registry = {NAME: _plugin(PluginStatus.ENABLED)}
    with _as_worker(monkeypatch, registry, store):
        assert await _dispatch(tools) == (["ran"], True)
        await pes.decide_plugin_enabled(NAME, False, ADMIN, PluginLoader([]), store)
        assert await _dispatch(tools) == ([], False), "no TTL wait for the worker that took the decision"
        await pes.decide_plugin_enabled(NAME, True, ADMIN, PluginLoader([]), store)
        assert await _dispatch(tools) == (["ran"], True)


@pytest.mark.asyncio
async def test_an_unreadable_table_changes_no_status(tools, monkeypatch):
    def broken():
        raise RuntimeError("database down")

    store = pes.PluginEnableStore(broken)
    registry = {NAME: _plugin(PluginStatus.ENABLED)}
    with _as_worker(monkeypatch, registry, store):
        assert await _dispatch(tools) == (["ran"], True)
    assert registry[NAME].status == PluginStatus.ENABLED


@pytest.mark.asyncio
async def test_a_plugin_without_a_row_is_left_alone(factory, tools, monkeypatch):
    store = pes.PluginEnableStore(factory)
    registry = {NAME: _plugin(PluginStatus.ENABLED)}
    with _as_worker(monkeypatch, registry, store):
        assert await _dispatch(tools) == (["ran"], True)


def test_the_route_no_longer_tells_an_admin_other_workers_need_a_restart():
    message = pes.plugin_decision_message(NAME, False, True)
    assert "restart" not in message
    assert f"{TTL:g} seconds" in message
    assert pes.plugin_decision_message(NAME, True, False) == f"Plugin {NAME} enabled; load it or restart to activate"


class _DirLoader(PluginLoader):
    def __init__(self, plugin_dir):
        super().__init__([])
        self._manifest_dirs = {NAME: plugin_dir} if plugin_dir else {}


@pytest.mark.asyncio
async def test_an_enable_records_the_files_checksum_and_a_disable_keeps_it(factory, tmp_path, monkeypatch):
    plugin_dir = tmp_path / NAME
    plugin_dir.mkdir()
    _write(plugin_dir / "plugin.json", "{}")
    _write(plugin_dir / "main.py", "X = 1\n")
    store = pes.PluginEnableStore(factory)
    registry = {NAME: _plugin(PluginStatus.DISABLED)}
    monkeypatch.setattr(PluginRegistry, "_plugins", registry)
    await pes.decide_plugin_enabled(NAME, True, ADMIN, _DirLoader(plugin_dir), store)
    recorded = await store.content_sha256(NAME)
    assert recorded == content_checksum(plugin_dir)
    await pes.decide_plugin_enabled(NAME, False, ADMIN, _DirLoader(plugin_dir), store)
    assert await store.content_sha256(NAME) == recorded, "a disable does not touch the record"
    _write(plugin_dir / "main.py", "X = 2\n")
    await pes.decide_plugin_enabled(NAME, True, ADMIN, _DirLoader(plugin_dir), store)
    assert await store.content_sha256(NAME) == content_checksum(plugin_dir) != recorded


@pytest.mark.asyncio
async def test_an_enable_with_an_unknown_directory_records_no_checksum(factory, monkeypatch):
    store = pes.PluginEnableStore(factory)
    monkeypatch.setattr(PluginRegistry, "_plugins", {NAME: _plugin(PluginStatus.DISABLED)})
    await store.put([(NAME, False, pes.SOURCE_ADMIN, "u")], {NAME: "old"})
    await pes.decide_plugin_enabled(NAME, True, ADMIN, _DirLoader(None), store)
    assert await store.content_sha256(NAME) is None, "an old checksum must not vouch for files nobody hashed"


@pytest.mark.asyncio
async def test_a_row_written_before_checksums_existed_reads_as_unrecorded(factory):
    store = pes.PluginEnableStore(factory)
    await store.put([(NAME, True, pes.SOURCE_GRANDFATHERED, pes.SYSTEM_ACTOR)])
    assert await store.content_sha256(NAME) is None
    assert await store.content_sha256("never_seen") is None
