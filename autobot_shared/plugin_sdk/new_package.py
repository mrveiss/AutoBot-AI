# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Create a module, extension or plugin with a valid manifest and a passing test (#24017).

    python -m autobot_shared.plugin_sdk.new_package plugin my_plugin --into ~/packages

Everything on the command line is untrusted: the name is one importable lowercase word, the target directory
must not exist yet, and nothing is ever written over.
"""

from __future__ import annotations

import argparse
import importlib.util
import keyword
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from .base import BASE_PACKAGE, PackageLevel
from .package_template import manifest_data, package_files

_NAME = re.compile(r"[a-z][a-z0-9_]{0,62}")
_RESERVED = frozenset({BASE_PACKAGE, "plugins", "plugin_sdk", "autobot_shared", "test", "tests"})


class PackageRefused(ValueError):
    """Why no package was created."""


def _refuse_name(name: str) -> None:
    if not _NAME.fullmatch(name):
        raise PackageRefused("the name must be a lowercase word: letters, digits and _, starting with a letter")
    if keyword.iskeyword(name) or keyword.issoftkeyword(name) or keyword.iskeyword(name.capitalize()):
        raise PackageRefused(f"'{name}' is a word Python keeps for itself")
    known = name in _RESERVED or name in sys.stdlib_module_names or name in sys.modules
    if known or importlib.util.find_spec(name) is not None:
        raise PackageRefused(f"'{name}' is taken by Python, AutoBot or an installed module")


def create_package(level: str, name: str, into: Path, *, extends: str | None = None, author: str = "") -> Path:
    """Write the new package to ``into/name`` and return that directory; raises ``PackageRefused``."""
    if level == PackageLevel.EXTENSION.value and extends in (None, BASE_PACKAGE):
        raise PackageRefused("an extension must name its module: --extends <package>")
    if not into.is_dir():
        raise PackageRefused(f"{into} is not a directory")
    target = into / name
    if _NAME.fullmatch(name) and (target.exists() or target.is_symlink()):
        raise PackageRefused(f"{target} already exists; nothing was written")
    _refuse_name(name)
    try:
        manifest = manifest_data(level, name, extends or BASE_PACKAGE, author or "unknown")
    except ValueError as error:
        raise PackageRefused(f"the manifest would be refused: {error}") from error
    try:
        target.mkdir()
    except FileExistsError as error:
        raise PackageRefused(f"{target} already exists; nothing was written") from error
    for file_name, content in package_files(manifest).items():
        with (target / file_name).open("x", encoding="utf-8") as handle:
            handle.write(content)
    return target


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="new_package", description="Create a new AutoBot package.")
    parser.add_argument("level", choices=[level.value for level in PackageLevel])
    parser.add_argument("name", help="lowercase letters, digits and _")
    parser.add_argument("--extends", help="the parent package; required for an extension")
    parser.add_argument("--into", type=Path, default=Path("."), help="an existing directory (default: here)")
    parser.add_argument("--author", default="", help="written into plugin.json")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _arguments(argv)
    try:
        target = create_package(args.level, args.name, args.into, extends=args.extends, author=args.author)
    except PackageRefused as refusal:
        sys.stderr.write(f"{refusal}\n")
        return 1
    sys.stdout.write(f"created {target}\ntest it: python -m pytest {target}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
