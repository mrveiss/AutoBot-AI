# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The public surface matches its record, and a change the version does not say fails (#24017)."""

import pytest

from autobot_shared.plugin_sdk import public_surface
from autobot_shared.plugin_sdk.base import BASE_CONTRACT_VERSION

_BASE_PLUGIN = "autobot_shared.plugin_sdk.base:BasePlugin"
_MANIFEST = "autobot_shared.plugin_sdk.base:PluginManifest"


def _next(part: str) -> str:
    major, minor = (int(number) for number in BASE_CONTRACT_VERSION.split("."))
    return f"{major + 1}.0" if part == "major" else f"{major}.{minor + 1}"


def test_the_public_surface_is_the_one_on_record() -> None:
    listed = [f"{module}:{name}" for module, names in public_surface.PUBLIC.items() for name in names]

    assert public_surface.check() == []
    assert [name for name, _value in public_surface.public_names()] == listed


def _without_a_name(shapes):
    del shapes[_BASE_PLUGIN]


def _without_a_method(shapes):
    shapes[_BASE_PLUGIN] = [line for line in shapes[_BASE_PLUGIN] if " reload(" not in line]


def _with_a_changed_signature(shapes):
    shapes[_BASE_PLUGIN] = [line.replace("get_info(self)", "get_info(self, full)") for line in shapes[_BASE_PLUGIN]]


def _with_a_new_required_field(shapes):
    shapes[_MANIFEST] = shapes[_MANIFEST] + ["field licence: str (required)"]


@pytest.mark.parametrize(
    "change", [_without_a_name, _without_a_method, _with_a_changed_signature, _with_a_new_required_field]
)
def test_a_breaking_change_fails_until_the_major_version_changes(change) -> None:
    shapes = public_surface.current_shapes()
    change(shapes)

    for version in (BASE_CONTRACT_VERSION, _next("minor")):
        assert any("major" in problem for problem in public_surface.check(shapes, version))
    assert not any("needs a new" in problem for problem in public_surface.check(shapes, _next("major")))


def test_an_addition_needs_a_new_minor_version() -> None:
    shapes = public_surface.current_shapes()
    shapes[_MANIFEST] = shapes[_MANIFEST] + ["field licence: str"]

    assert any("minor" in problem for problem in public_surface.check(shapes))
    assert public_surface.check(shapes, _next("minor")) == [
        "the record is out of date: run python -m autobot_shared.plugin_sdk.public_surface"
    ]


def test_a_name_cannot_be_removed_without_having_been_deprecated() -> None:
    shapes = public_surface.current_shapes()
    _without_a_name(shapes)

    assert f"{_BASE_PLUGIN} was removed without having been deprecated" in public_surface.check(shapes, _next("major"))


def test_the_record_is_not_written_over_a_change_the_version_does_not_say(tmp_path, monkeypatch) -> None:
    record = tmp_path / "surface.json"
    record.write_text(public_surface.RECORD.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(public_surface, "RECORD", record)
    shapes = public_surface.current_shapes()
    _without_a_name(shapes)
    monkeypatch.setattr(public_surface, "current_shapes", lambda: shapes)

    assert public_surface.main() == 1
    assert record.read_text(encoding="utf-8") != ""
    assert _BASE_PLUGIN in record.read_text(encoding="utf-8")
