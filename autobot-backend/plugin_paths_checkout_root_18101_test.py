# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The checkout core root exists only when the code runs from a checkout (#18101).

`plugin_paths` used to name it `Path(__file__).resolve().parents[1] / "plugins"`: the repo root in a
checkout, the INSTALL root on a host (where `plugin_paths.py` sits at `<install>/autobot-backend/`),
which has no `plugins/`. The trusted-root list then carried a phantom and every start logged
"Core plugins directory ... is unreadable".
"""

from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

import plugin_paths

_CORE = Path("plugins") / "core-plugins"


def _install_layout(base: Path) -> Path:
    """`<base>/autobot_shared`, `<base>/autobot-backend/plugins/core-plugins`: no `.git`, no `plugins/` at the root."""
    (base / "autobot_shared").mkdir(parents=True)
    plugins = base / "autobot-backend" / "plugins"
    (plugins / "core-plugins" / "shipped").mkdir(parents=True)
    (plugins / "core-plugins.manifest.json").write_text('["shipped"]', encoding="utf-8")
    return plugins


def _checkout_layout(base: Path) -> Path:
    (base / ".git").mkdir(parents=True)
    (base / "autobot_shared").mkdir()
    (base / _CORE / "listed").mkdir(parents=True)
    return base / _CORE


def _pointed_at(module: ModuleType, monkeypatch: pytest.MonkeyPatch, base: Path, plugins_path: Path) -> None:
    monkeypatch.setattr(module, "project_root", lambda: base)
    monkeypatch.setattr(module, "config", SimpleNamespace(path=SimpleNamespace(plugins_path=plugins_path)))


def test_a_checkout_layout_yields_the_checkout_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    core = _checkout_layout(tmp_path)
    _pointed_at(plugin_paths, monkeypatch, tmp_path, tmp_path / "elsewhere")

    assert plugin_paths.checkout_core_root() == core
    assert plugin_paths.trusted_plugin_roots()[-1] == core
    assert plugin_paths.shipped_core_names(core) == frozenset({"listed"}), "the listing is authoritative, no manifest"


def test_an_install_layout_has_no_checkout_root_and_no_phantom(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    plugins = _install_layout(tmp_path)
    _pointed_at(plugin_paths, monkeypatch, tmp_path, plugins)

    assert plugin_paths.checkout_core_root() is None
    roots = plugin_paths.trusted_plugin_roots()
    assert roots == [plugins / "core-plugins"]
    with caplog.at_level("WARNING", logger=plugin_paths.logger.name):
        shipped = plugin_paths.shipped_names_by_root(roots)
    assert shipped[roots[0].resolve()] == frozenset({"shipped"})
    assert not [r for r in caplog.records if "unreadable" in r.getMessage()]


def test_an_undeterminable_root_is_no_checkout_root(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse() -> Path:
        raise plugin_paths.ProjectRootUndeterminable("none")

    monkeypatch.setattr(plugin_paths, "project_root", refuse)
    assert plugin_paths.checkout_core_root() is None


def _module_installed_at(base: Path) -> ModuleType:
    """This module's source, copied to where a deploy puts it: `<base>/autobot-backend/plugin_paths.py`."""
    target = base / "autobot-backend" / "plugin_paths.py"
    shutil.copyfile(plugin_paths.__file__, target)
    spec = importlib.util.spec_from_file_location("plugin_paths_installed_18101", target)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_contrast_the_depth_form_names_a_phantom_that_the_resolver_form_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fails on the old `parents[1]` anchor: from `<base>/autobot-backend/` it is `<base>/plugins`, which is absent."""
    plugins = _install_layout(tmp_path)
    installed = _module_installed_at(tmp_path)
    _pointed_at(installed, monkeypatch, tmp_path, plugins)

    phantom = Path(installed.__file__).resolve().parents[1] / _CORE
    assert not phantom.exists(), "the depth form resolves to a directory an install does not have"
    assert phantom not in installed.trusted_plugin_roots()
    assert all(root.exists() for root in installed.trusted_plugin_roots())
