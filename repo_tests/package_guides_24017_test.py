# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The package guides' own commands are run, their files are the created ones, and every public name is listed."""

from __future__ import annotations

import asyncio
import re
import shlex

from repo_tests._paths import repo_root

from autobot_shared.plugin_sdk.new_package import main
from autobot_shared.plugin_sdk.package_check import check_package
from autobot_shared.plugin_sdk.package_template import manifest_data, package_files
from autobot_shared.plugin_sdk.public_surface import PUBLIC, current_shapes

_COMMAND = "python -m autobot_shared.plugin_sdk.new_package "


def _guides() -> str:
    text = (repo_root() / "docs" / "developer" / "PLUGIN_SDK.md").read_text(encoding="utf-8")
    start = text.index("## Packages: create, test, install")
    return text[start : text.index("## Core Components")]


def test_every_guide_command_creates_a_package_that_passes(tmp_path) -> None:
    commands = [line for line in _guides().splitlines() if line.startswith(_COMMAND)]
    levels = []
    for command in commands:
        argv = shlex.split(command.removeprefix(_COMMAND))
        argv[argv.index("--into") + 1] = str(tmp_path)
        assert main(argv) == 0, command
        assert asyncio.run(check_package(tmp_path / argv[1])) == [], command
        levels.append(argv[0])

    assert sorted(levels) == ["extension", "module", "plugin"]


def test_the_shown_files_are_the_created_ones() -> None:
    files = package_files(manifest_data("plugin", "call_counter", "base", "unknown"))
    shown = re.findall(r"^```(?:python|json)\n(.*?)^```", _guides(), flags=re.DOTALL | re.MULTILINE)

    assert shown == [files["main.py"], files["plugin.json"]]


def test_every_public_name_is_in_the_guide() -> None:
    guides = _guides()

    names = {key.rpartition(":")[2] for key in current_shapes()} | {n for group in PUBLIC.values() for n in group}
    missing = sorted(name for name in names if f"`{name}`" not in guides)

    assert missing == []
