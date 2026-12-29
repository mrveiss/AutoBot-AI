# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Parents and dependencies load first, and what cannot load says why (#18502, #23843)."""

import json
import sys
import textwrap
from types import SimpleNamespace

import pytest

from autobot_shared.plugin_sdk import PluginManager
from autobot_shared.plugin_sdk.base import BASE_CONTRACT_VERSION, PluginManifest, PluginRegistry, PluginStatus
from autobot_shared.plugin_sdk.package_order import parents_first, plan_load_order

# The record is looked up when called, through ``sys.modules``: each test sets its own stand-in there.
_MODULE = """
    import sys

    from autobot_shared.plugin_sdk import BasePlugin

    class P(BasePlugin):
        async def initialize(self):
            sys.modules["pkg_order_events"].EVENTS.append(("start", self.manifest.name))

        async def shutdown(self):
            sys.modules["pkg_order_events"].EVENTS.append(("stop", self.manifest.name))
"""

#: Methods a package may add to its class: an enable() that fails, and one that switches its parent off first.
_ENABLE_RAISES = """
        async def enable(self):
            raise RuntimeError("cannot start")
"""
_ENABLE_SWITCHES_PARENT_OFF = """
        async def enable(self):
            from autobot_shared.plugin_sdk.base import PluginRegistry

            await PluginRegistry().get_plugin("parent").disable()
            await super().enable()
"""

EVENTS: list[tuple[str, str]] = []


def manifest(name: str, **fields) -> PluginManifest:
    base = {"name": name, "version": "1.0.0", "display_name": name, "description": name, "author": "mrveiss"}
    return PluginManifest(**{**base, "entry_point": f"pkg_order_{name}.main", **fields})


def write_package(root, name: str, methods: str = "", **fields) -> None:
    """One package on disk; its code records when it starts and stops."""
    directory = root / f"pkg_order_{name}"
    directory.mkdir()
    (directory / "__init__.py").write_text("", encoding="utf-8")
    (directory / "main.py").write_text(textwrap.dedent(_MODULE + methods), encoding="utf-8")
    data = manifest(name, **fields).model_dump(mode="json", exclude_unset=True)
    (directory / "plugin.json").write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    monkeypatch.setattr(PluginRegistry, "_plugins", {})
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setitem(sys.modules, "pkg_order_events", SimpleNamespace(EVENTS=EVENTS))
    EVENTS.clear()
    before = dict(sys.modules)
    yield
    # Tests reuse package names with other code, and the loader also binds `plugin_sdk` aliases, replacing entries
    # that exist: forget what is new and put every replaced module back.
    for name in set(sys.modules) - set(before):
        del sys.modules[name]
    for name, module in before.items():
        if sys.modules.get(name) is not module:
            sys.modules[name] = module


def controlled_order(manager: PluginManager, monkeypatch, names: list[str]) -> None:
    """Discovery hands the packages over in *names* order, whatever the filesystem does."""
    real = manager._loader.discover_plugins

    def discover():
        found = {m.name: m for m in real()}
        return [found[name] for name in names]

    monkeypatch.setattr(manager._loader, "discover_plugins", discover)


def started() -> list[str]:
    return [name for kind, name in EVENTS if kind == "start"]


@pytest.mark.asyncio
async def test_a_dependent_discovered_first_still_loads_after_its_dependency(tmp_path, monkeypatch) -> None:
    write_package(tmp_path, "bee", dependencies=["ay"])
    write_package(tmp_path, "ay")
    manager = PluginManager([tmp_path])
    controlled_order(manager, monkeypatch, ["bee", "ay"])

    await manager.startup()

    assert started() == ["ay", "bee"]
    assert manager.get_load_report()["failed"] == []


@pytest.mark.asyncio
async def test_a_parent_loads_before_its_children_whatever_the_order_on_disk(tmp_path, monkeypatch) -> None:
    write_package(tmp_path, "leaf", extends="middle")
    write_package(tmp_path, "middle", level="extension", extends="top")
    write_package(tmp_path, "top", level="module")
    manager = PluginManager([tmp_path])
    controlled_order(manager, monkeypatch, ["leaf", "middle", "top"])

    await manager.startup()

    assert started() == ["top", "middle", "leaf"]


@pytest.mark.asyncio
async def test_shutdown_unloads_a_dependent_before_what_it_depends_on(tmp_path, monkeypatch) -> None:
    write_package(tmp_path, "ay")
    write_package(tmp_path, "bee", dependencies=["ay"])
    manager = PluginManager([tmp_path])
    await manager.startup()
    EVENTS.clear()

    await manager.shutdown()

    assert EVENTS == [("stop", "bee"), ("stop", "ay")]


@pytest.mark.asyncio
async def test_two_separate_cycles_fail_only_their_members_and_what_needs_them(tmp_path, caplog) -> None:
    for name, needs in {"a": "b", "b": "a", "c": "d", "d": "c"}.items():
        write_package(tmp_path, name, dependencies=[needs])
    write_package(tmp_path, "downstream", dependencies=["a"])
    write_package(tmp_path, "unrelated")
    manager = PluginManager([tmp_path])

    await manager.startup()
    report = manager.get_load_report()

    assert started() == ["unrelated"]
    assert report["failed"] == ["a", "b", "c", "d", "downstream"]
    assert report["refused"]["a"] == "is in a dependency cycle: a -> b -> a"
    assert report["refused"]["c"] == "is in a dependency cycle: c -> d -> c"
    assert report["refused"]["downstream"].startswith("needs 'a', which is refused: is in a dependency cycle")
    assert "a -> b -> a" in caplog.text and "c -> d -> c" in caplog.text


@pytest.mark.asyncio
async def test_a_missing_name_fails_every_package_that_needs_it_and_names_it(tmp_path) -> None:
    write_package(tmp_path, "needs", dependencies=["ghost"])
    write_package(tmp_path, "needs-needs", dependencies=["needs"])
    write_package(tmp_path, "orphan", extends="nobody")
    write_package(tmp_path, "unrelated")
    manager = PluginManager([tmp_path])

    await manager.startup()
    refused = manager.get_load_report()["refused"]

    assert started() == ["unrelated"]
    assert "'ghost'" in refused["needs"] and "'ghost'" in refused["needs-needs"]
    assert "'nobody'" in refused["orphan"]


class _Gate:
    """Admits everything but the names it is told an operator has not enabled."""

    def __init__(self, off: set[str]) -> None:
        self.off = off

    async def admit(self, manifests, locations):
        return [m for m in manifests if m.name not in self.off]

    async def still_admitted(self, plugin_name):
        return plugin_name not in self.off


@pytest.mark.asyncio
async def test_a_disabled_parent_is_told_apart_from_a_missing_one(tmp_path) -> None:
    write_package(tmp_path, "parent", level="module")
    write_package(tmp_path, "child", extends="parent")
    write_package(tmp_path, "grandchild", extends="child")
    write_package(tmp_path, "lost", extends="ghost")
    manager = PluginManager([tmp_path], enable_gate=_Gate({"parent"}))

    await manager.startup()
    report = manager.get_load_report()

    assert started() == []
    assert report["refused"]["child"] == "parent 'parent' is disabled"
    assert report["refused"]["grandchild"] == "parent 'child' is disabled"
    assert "not found" in report["refused"]["lost"]
    assert report["failed"] == ["lost"]


@pytest.mark.asyncio
async def test_unloading_a_parent_switches_its_child_off(tmp_path) -> None:
    write_package(tmp_path, "parent", level="module")
    write_package(tmp_path, "child", extends="parent")
    manager = PluginManager([tmp_path])
    await manager.startup()

    await manager._loader.unload_plugin("parent")

    assert PluginRegistry().get_plugin("child").status == PluginStatus.DISABLED


def test_ties_are_ordered_by_name_whatever_the_order_given() -> None:
    names = ["zed", "amy", "kim"]
    ordered, refused = plan_load_order([manifest(name) for name in names])

    assert [m.name for m in ordered] == ["amy", "kim", "zed"] and refused == {}
    assert parents_first([manifest(name) for name in reversed(names)]) == ["amy", "kim", "zed"]


@pytest.mark.parametrize("wanted", ["2.0", "0.9", "1.2"])
def test_an_unsupported_major_or_a_newer_minor_is_refused_with_a_clear_message(wanted) -> None:
    ordered, refused = plan_load_order([manifest("new", base_version=wanted)])

    assert ordered == []
    assert refused["new"] == (
        f"needs base contract version {wanted}, which this base ({BASE_CONTRACT_VERSION}) does not support"
    )


@pytest.mark.parametrize("wanted", [None, "1.0"])
def test_no_declared_version_or_the_current_one_loads(wanted) -> None:
    assert plan_load_order([manifest("ok", base_version=wanted)])[1] == {}


@pytest.mark.asyncio
async def test_a_parent_that_failed_to_start_is_not_called_disabled(tmp_path, caplog) -> None:
    write_package(tmp_path, "parent", methods=_ENABLE_RAISES, level="module")
    write_package(tmp_path, "child", extends="parent")
    manager = PluginManager([tmp_path])

    await manager.startup()
    report = manager.get_load_report()

    assert report["refused"]["child"] == "parent 'parent' did not start"
    assert report["failed"] == ["child", "parent"]
    assert "loaded 0 of 2" in caplog.text


@pytest.mark.asyncio
async def test_a_parent_switched_off_while_the_child_enables_drops_the_child(tmp_path) -> None:
    write_package(tmp_path, "parent", level="module")
    write_package(tmp_path, "child", methods=_ENABLE_SWITCHES_PARENT_OFF, extends="parent")
    manager = PluginManager([tmp_path])

    await manager.startup()
    report = manager.get_load_report()

    assert PluginRegistry().get_plugin("child") is None
    assert report["refused"]["child"] == "parent 'parent' is disabled"
    assert (report["loaded"], report["failed"]) == (1, [])


@pytest.mark.asyncio
async def test_a_child_unloaded_for_its_parent_is_not_counted_loaded_when_the_parent_returns(
    tmp_path, monkeypatch
) -> None:
    write_package(tmp_path, "parent", level="module")
    write_package(tmp_path, "child", methods=_ENABLE_SWITCHES_PARENT_OFF, extends="parent")
    manager = PluginManager([tmp_path])
    unload = manager._loader.unload_plugin

    async def unload_then_bring_the_parent_back(name):
        await unload(name)
        await PluginRegistry().get_plugin("parent").enable()

    monkeypatch.setattr(manager._loader, "unload_plugin", unload_then_bring_the_parent_back)

    await manager.startup()
    report = manager.get_load_report()

    assert PluginRegistry().get_plugin("child") is None
    assert report["refused"]["child"] == "parent 'parent' was switched off while it was starting"
    assert (report["loaded"], report["failed"]) == (1, ["child"])


@pytest.mark.asyncio
@pytest.mark.parametrize("order", [["one", "two"], ["two", "one"]])
async def test_startup_loads_neither_of_two_enabled_claimants(tmp_path, monkeypatch, order) -> None:
    for name in order:
        write_package(tmp_path, name, owns={"routes": ["/shared"]})
    manager = PluginManager([tmp_path])
    controlled_order(manager, monkeypatch, order)

    await manager.startup()
    report = manager.get_load_report()

    assert started() == []
    assert report["failed"] == ["one", "two"]
    assert report["refused"]["one"] == "claims the routes entry '/shared', also claimed by 'two'"
