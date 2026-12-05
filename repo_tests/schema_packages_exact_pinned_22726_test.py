# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The packages that shape the generated OpenAPI/API types are exact-pinned in constraints/shared.txt (#22726)."""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from repo_tests._paths import repo_root

SCHEMA_PACKAGES = ("fastapi", "pydantic", "pydantic-core", "python-multipart", "starlette")
_LINE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(===|==|>=|<=|~=|!=|>|<)\s*([^\s,#;]+)")


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def not_exact(text: str) -> list[str]:
    """Return the schema packages that are missing or not pinned with a single `==`."""
    ops: dict[str, list[str]] = {}
    for line in text.splitlines():
        m = _LINE.match(line)
        if m and _norm(m.group(1)) in SCHEMA_PACKAGES:
            ops.setdefault(_norm(m.group(1)), []).append(m.group(2))
    return [p for p in SCHEMA_PACKAGES if ops.get(p) != ["=="]]


def test_shared_constraints_pin_schema_packages_exactly():
    text = (repo_root() / "constraints/shared.txt").read_text(encoding="utf-8")
    assert not_exact(text) == [], "schema-shaping packages must be `==` pinned in constraints/shared.txt (#22726)"


def test_contrast_floor_and_missing_pins_are_named():
    text = "fastapi>=0.165.1\npydantic==2.14.4\nstarlette==1.10.0\npython_multipart==0.0.34\n"
    assert not_exact(text) == ["fastapi", "pydantic-core"]
    good = "fastapi==1\npydantic==2\npydantic-core==3\npython-multipart==4\nstarlette==5\n"
    assert not_exact(good) == []


def _lists_schema_package(root: Path, directory: str) -> bool:
    """True when a manifest in the dependabot `directory` names one of the five packages."""
    base = root / directory.lstrip("/")
    files = [*base.glob("*requirements*.txt"), *base.glob("requirements*/*.txt"), *base.glob("pyproject.toml")]
    if directory == "/":
        files += list((root / "constraints").glob("*.txt"))
    for f in files:
        for line in f.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*[\"']?([A-Za-z0-9._-]+)", line)
            if m and _norm(m.group(1)) in SCHEMA_PACKAGES:
                return True
    return False


def misplaced_groups(config: dict, lists_packages) -> list[str]:
    """pip entries naming a schema package whose `schema-types` group is absent or not before `all-dependencies`."""
    bad = []
    for entry in config["updates"]:
        if entry["package-ecosystem"] != "pip" or not lists_packages(entry["directory"]):
            continue
        groups = list((entry.get("groups") or {}))
        if "schema-types" not in groups or groups.index("schema-types") > groups.index("all-dependencies"):
            bad.append(entry["directory"])
    return bad


def test_dependabot_pip_entries_group_schema_packages_ahead_of_catch_all():
    root = repo_root()
    config = yaml.safe_load((root / ".github/dependabot.yml").read_text(encoding="utf-8"))
    assert misplaced_groups(config, lambda d: _lists_schema_package(root, d)) == []
    assert not [
        e["directory"]
        for e in config["updates"]
        if e["package-ecosystem"] != "pip" and "schema-types" in (e.get("groups") or {})
    ], "a schema-types group outside a pip entry does nothing (#22726)"


def test_contrast_group_under_github_actions_is_flagged():
    wrong = {
        "updates": [
            {"package-ecosystem": "pip", "directory": "/", "groups": {"all-dependencies": {}}},
            {"package-ecosystem": "github-actions", "directory": "/", "groups": {"schema-types": {}}},
        ]
    }
    assert misplaced_groups(wrong, lambda d: True) == ["/"]
    after = {
        "updates": [
            {"package-ecosystem": "pip", "directory": "/", "groups": {"all-dependencies": {}, "schema-types": {}}}
        ]
    }
    assert misplaced_groups(after, lambda d: True) == ["/"]
