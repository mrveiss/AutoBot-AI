# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Connection points (#23842): absent, broken and misdeclared packages all yield no provider."""

import json
import os

import pytest

from autobot_shared.plugin_sdk.connection_points import (
    DECLARATION_FILE,
    ConnectionPoints,
    ConnectionPointUnavailable,
)

PACKAGE = "cp_probe_pkg"


def _package(root, declarations, name=PACKAGE, marker=True):
    package = root / name
    package.mkdir()
    if marker:
        (package / "__init__.py").write_text("VALUE = 'filled'\n", encoding="utf-8")
    text = declarations if isinstance(declarations, str) else json.dumps(declarations)
    (package / DECLARATION_FILE).write_text(text, encoding="utf-8")


def test_a_declared_member_of_the_package_is_provided(tmp_path, monkeypatch) -> None:
    _package(tmp_path, {"a.point": f"{PACKAGE}:VALUE"})
    monkeypatch.syspath_prepend(str(tmp_path))
    points = ConnectionPoints(tmp_path)

    assert points.declared("a.point")
    assert points.require("a.point") == "filled"


def test_nothing_installed_is_not_declared_and_not_provided(tmp_path) -> None:
    points = ConnectionPoints(tmp_path)

    assert not points.declared("a.point")
    assert points.provider("a.point") is None
    with pytest.raises(ConnectionPointUnavailable):
        points.require("a.point")


def test_a_package_that_cannot_be_loaded_stays_declared_and_is_logged(tmp_path, caplog) -> None:
    _package(tmp_path, {"a.point": "cp_broken_pkg.missing:VALUE"}, name="cp_broken_pkg")
    points = ConnectionPoints(tmp_path)  # not on sys.path: the import fails

    assert points.provider("a.point") is None
    assert points.declared("a.point")
    assert "cannot be loaded" in caplog.text


@pytest.mark.parametrize("target", ["os:sep", "cp_probe_pkg_other:VALUE", "cp_probe_pkg", ""])
def test_a_declaration_outside_its_own_package_is_refused(tmp_path, target) -> None:
    _package(tmp_path, {"a.point": target})
    points = ConnectionPoints(tmp_path)

    assert points.provider("a.point") is None
    assert points.declared("a.point")


def test_a_symlinked_alias_is_not_a_second_package(tmp_path, monkeypatch) -> None:
    _package(tmp_path, {"a.point": f"{PACKAGE}:VALUE"})
    (tmp_path / "alias").symlink_to(".", target_is_directory=True)  # the backend tree has such a link to itself
    monkeypatch.syspath_prepend(str(tmp_path))

    assert ConnectionPoints(tmp_path).require("a.point") == "filled"


def test_a_point_two_packages_declare_is_refused(tmp_path, monkeypatch) -> None:
    _package(tmp_path, {"a.point": "cp_first:VALUE"}, name="cp_first")
    _package(tmp_path, {"a.point": "cp_second:VALUE"}, name="cp_second")
    monkeypatch.syspath_prepend(str(tmp_path))

    assert ConnectionPoints(tmp_path).provider("a.point") is None


def test_an_unreadable_declaration_means_absence_is_unknown(tmp_path) -> None:
    _package(tmp_path, "{not json")
    points = ConnectionPoints(tmp_path)

    assert points.declared("any.point")
    assert points.provider("any.point") is None


def test_a_directory_that_is_not_a_package_declares_nothing(tmp_path) -> None:
    _package(tmp_path, {"a.point": f"{PACKAGE}:VALUE"}, marker=False)

    assert not ConnectionPoints(tmp_path).declared("a.point")


@pytest.mark.parametrize("folder", ["data/planted", "uploads/planted", "kept/data", "plain/planted"])
def test_a_planted_folder_declares_nothing(tmp_path, folder) -> None:
    """Under a data or upload directory, or below a directory that is not a package."""
    planted = tmp_path / folder
    planted.mkdir(parents=True)
    package = folder.replace("/", ".")
    (planted / "__init__.py").write_text("", encoding="utf-8")
    (planted / "connection_points.json").write_text(json.dumps({"a.point": f"{package}:VALUE"}), encoding="utf-8")
    if not folder.startswith("plain/"):
        (planted.parent / "__init__.py").write_text("", encoding="utf-8")

    assert not ConnectionPoints(tmp_path).declared("a.point")


def test_what_was_found_is_logged_once(tmp_path, caplog) -> None:
    _package(tmp_path, {"a.point": f"{PACKAGE}:VALUE"})
    points = ConnectionPoints(tmp_path)

    with caplog.at_level("INFO"):
        points.declared("a.point")
        points.declared("a.point")

    assert caplog.text.count("Connection point declarations read from") == 1
    assert PACKAGE in caplog.text and "a.point" in caplog.text


def test_a_folder_that_cannot_be_listed_is_unreadable(tmp_path, monkeypatch, caplog) -> None:
    def _refuse(path):
        raise PermissionError("no listing")

    monkeypatch.setattr(os, "scandir", _refuse)

    assert ConnectionPoints(tmp_path).declared("any.point")
    assert "Cannot list" in caplog.text


@pytest.mark.parametrize("behind", ["outside", "data"])
def test_a_symlinked_directory_holding_a_declaration_is_unknown_not_absent(tmp_path, caplog, behind) -> None:
    root = tmp_path / "root"
    root.mkdir()
    real = tmp_path if behind == "outside" else root / "data"
    real.mkdir(exist_ok=True)
    _package(real, {"a.point": f"{PACKAGE}:VALUE"})
    (root / "linked").symlink_to(real / PACKAGE, target_is_directory=True)
    points = ConnectionPoints(root)

    assert points.declared("a.point") and points.provider("a.point") is None
    assert "behind the symlinked directory" in caplog.text


def test_a_link_to_a_directory_already_read_is_silent(tmp_path, caplog) -> None:
    _package(tmp_path, {"a.point": f"{PACKAGE}:VALUE"})
    (tmp_path / "self").symlink_to(".", target_is_directory=True)
    (tmp_path / "again").symlink_to(PACKAGE, target_is_directory=True)
    points = ConnectionPoints(tmp_path)

    assert points.declared("a.point") and not points.declared("other.point")
    assert "symlinked" not in caplog.text


@pytest.mark.parametrize("name", ["__init__.py", "connection_points.json"])
def test_a_file_that_cannot_be_checked_is_unknown_not_absent(tmp_path, monkeypatch, caplog, name) -> None:
    """The error is raised here rather than by a file mode, so the test holds when run as root."""
    _package(tmp_path, {"a.point": f"{PACKAGE}:VALUE"})
    real_stat = os.stat

    def _refuse_one(path, *args, **kwargs):
        if str(path).endswith(f"{PACKAGE}{os.sep}{name}"):
            raise PermissionError("no access")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", _refuse_one)

    assert ConnectionPoints(tmp_path).declared("other.point")
    assert "Cannot check" in caplog.text
