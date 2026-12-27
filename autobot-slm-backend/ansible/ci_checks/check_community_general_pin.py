#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The community.general commit CI installs must be one the fleet could install too (#24034).

`ansible-role-facts-test` fetches the collection from its git repository at a pinned commit, because the public Galaxy
server is not always there. A commit id says nothing about the version, so this reads the version from the checkout and
compares it with the range in requirements.yml, and compares the ansible-core the collection needs with the fleet's pin.

Usage: check_community_general_pin.py <collection checkout> <requirements.yml> <constraints/ansible-core.txt>
Needs PyYAML and packaging, which every ansible-core install has.
"""

import re
import sys
from pathlib import Path

import yaml
from packaging.specifiers import SpecifierSet

COLLECTION = "community.general"
_CORE_PIN = re.compile(r"^ansible-core==(\S+)\s*$", re.MULTILINE)


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def fleet_version_range(requirements: Path) -> str:
    """The version range requirements.yml gives the collection; it must be listed there."""
    for entry in _load(requirements)["collections"]:
        if entry["name"] == COLLECTION:
            return entry["version"]
    raise SystemExit(f"{requirements} does not list {COLLECTION}")


def collection_pin_problems(checkout: Path, requirements: Path, core_constraints: Path) -> list[str]:
    """What is wrong with the pinned checkout; empty when the fleet could install it."""
    galaxy = _load(checkout / "galaxy.yml")
    name, version = f"{galaxy['namespace']}.{galaxy['name']}", str(galaxy["version"])
    if name != COLLECTION:
        return [f"the checkout is {name}, not {COLLECTION}"]
    pin = _CORE_PIN.search(core_constraints.read_text(encoding="utf-8"))
    if pin is None:
        return [f"{core_constraints} pins no ansible-core"]
    problems = []
    wanted = fleet_version_range(requirements)
    if not SpecifierSet(wanted).contains(version):
        problems.append(f"{COLLECTION} {version} is outside the fleet's range {wanted}")
    needs = _load(checkout / "meta" / "runtime.yml")["requires_ansible"]
    if not SpecifierSet(needs).contains(pin.group(1)):
        problems.append(f"{COLLECTION} {version} needs ansible-core {needs}, the fleet runs {pin.group(1)}")
    return problems


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__)
        return 2
    problems = collection_pin_problems(*map(Path, argv))
    for problem in problems:
        print(f"::error::{problem}")
    if not problems:
        print(f"OK: the pinned {COLLECTION} is one the fleet could install.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
