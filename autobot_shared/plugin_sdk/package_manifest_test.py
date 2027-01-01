# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One manifest for module, extension and plugin; existing files load unchanged (#23843)."""

import json

import pytest
from pydantic import ValidationError

from autobot_shared.paths import project_root
from autobot_shared.plugin_sdk import PluginLoader
from autobot_shared.plugin_sdk.base import PackageLevel, PackageOwns, PluginManifest

_CORE = sorted((project_root() / "plugins" / "core-plugins").glob("*/plugin.json"))
_FIELDS = {
    "name": "pkg",
    "version": "1.0.0",
    "display_name": "Pkg",
    "description": "x",
    "author": "mrveiss",
    "entry_point": "pkg.main",
}


@pytest.mark.parametrize("path", _CORE, ids=lambda path: path.parent.name)
def test_every_shipped_manifest_loads_unchanged_with_the_defaults(path) -> None:
    loaded = PluginManifest(**json.loads(path.read_text(encoding="utf-8")))

    assert (loaded.level, loaded.extends, loaded.base_version) == (PackageLevel.PLUGIN, "base", None)
    assert loaded.owns == PackageOwns()


def test_the_shipped_manifests_are_found() -> None:
    assert len(_CORE) >= 7


@pytest.mark.parametrize(
    "fields",
    [
        {"level": "app"},
        {"level": "module", "extends": "other"},
        {"level": "extension"},
        {"extends": "pkg"},
        {"name": "base"},
        {"base_version": "1"},
        {"base_version": "1." + "9" * 5000},  # more digits than int() reads
        {"base_version": "12345.0"},
        {"owns": {"tables": []}},
    ],
)
def test_a_manifest_that_breaks_a_rule_does_not_validate(fields) -> None:
    with pytest.raises(ValidationError):
        PluginManifest(**{**_FIELDS, **fields})


def _refused(tmp_path, text: str) -> dict:
    (tmp_path / "some-dir").mkdir()
    (tmp_path / "some-dir" / "plugin.json").write_text(text, encoding="utf-8")
    loader = PluginLoader([tmp_path])
    assert loader.discover_plugins() == []
    return loader.refused


def test_an_unknown_level_is_refused_by_name_without_a_path(tmp_path) -> None:
    refused = _refused(tmp_path, json.dumps({**_FIELDS, "level": "app"}))

    assert refused == {"pkg": "Invalid plugin manifest: level: Input should be 'module', 'extension' or 'plugin'"}


@pytest.mark.parametrize("name", ["base", "../elsewhere", 7])
def test_a_manifest_with_no_usable_name_is_reported_under_its_directory(tmp_path, name) -> None:
    assert list(_refused(tmp_path, json.dumps({**_FIELDS, "name": name}))) == ["some-dir"]


def test_a_file_that_is_not_json_says_so(tmp_path) -> None:
    assert _refused(tmp_path, "{not json") == {"some-dir": "plugin.json is not valid JSON (line 1, column 2)"}


def test_another_subsystems_manifest_is_not_reported(tmp_path) -> None:
    assert _refused(tmp_path, json.dumps({"name": "hook", "kind": "extension"})) == {}
