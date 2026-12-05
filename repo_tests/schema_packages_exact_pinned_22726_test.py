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
from repo_tests._reach import declare

SCHEMA_PACKAGES = ("fastapi", "pydantic", "pydantic-core", "python-multipart", "starlette")
PYTHON_ECOSYSTEMS = ("pip", "uv", "poetry")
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


#: Carries its directory so the glob-declaration sweep sees a real tree and the python filter can cover it.
CONSTRAINTS_GLOB = "constraints/*.txt"


def _manifests(root: Path, directory: str) -> list[Path]:
    """The dependency manifests dependabot reads for the `directory` entry."""
    base = root / directory.lstrip("/")
    files = [*base.glob("*requirements*.txt"), *base.glob("requirements*/*.txt"), *base.glob("pyproject.toml")]
    if directory == "/":
        files += list(root.glob(CONSTRAINTS_GLOB))
    return sorted(set(files))


def _python_manifests(root: Path) -> list[Path]:
    """Every manifest of every Python dependabot entry; empty on a tree with no config."""
    config_path = root / ".github/dependabot.yml"
    if not config_path.is_file():
        return []
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    entries = [e for e in config["updates"] if e["package-ecosystem"] in PYTHON_ECOSYSTEMS]
    return sorted({f for e in entries for f in _manifests(root, e["directory"])})


REACH = declare(
    "schema-packages-manifests",
    discover=_python_manifests,
    roots=(
        "autobot-backend",
        "autobot-browser-worker",
        "autobot-infrastructure",
        "autobot-npu-worker",
        "autobot-slm-backend",
        "autobot-tts-worker",
        "autobot_shared",
        "constraints",
        "pyproject.toml",
        "requirements",
    ),
    floor=37,
    growth=4,  # ~10%: a new worker's requirements file must not turn an unrelated PR red
    what="Python dependency manifests dependabot reads",
)


def _lists_schema_package(root: Path, directory: str) -> bool:
    """True when a manifest in the dependabot `directory` names one of the five packages."""
    for f in _manifests(root, directory):
        for line in f.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*[\"']?([A-Za-z0-9._-]+)", line)
            if m and _norm(m.group(1)) in SCHEMA_PACKAGES:
                return True
    return False


def misplaced_groups(config: dict, lists_packages) -> list[str]:
    """Python entries naming a schema package whose `schema-types` group is absent or not before `all-dependencies`."""
    bad = []
    for entry in config["updates"]:
        if entry["package-ecosystem"] not in PYTHON_ECOSYSTEMS or not lists_packages(entry["directory"]):
            continue
        groups = list((entry.get("groups") or {}))
        if "schema-types" not in groups or groups.index("schema-types") > groups.index("all-dependencies"):
            bad.append(entry["directory"])
    return bad


def misplaced_outside_python(config: dict) -> list[str]:
    """Entries of a non-Python ecosystem that carry a `schema-types` group, which does nothing there."""
    return [
        e["directory"]
        for e in config["updates"]
        if e["package-ecosystem"] not in PYTHON_ECOSYSTEMS and "schema-types" in (e.get("groups") or {})
    ]


def test_dependabot_python_entries_group_schema_packages_ahead_of_catch_all():
    root = repo_root()
    config = yaml.safe_load((root / ".github/dependabot.yml").read_text(encoding="utf-8"))
    REACH.completed(REACH.examined(root))
    assert misplaced_groups(config, lambda d: _lists_schema_package(root, d)) == []
    assert misplaced_outside_python(config) == [], "a schema-types group outside a Python entry does nothing (#22726)"


def test_contrast_group_absent_from_pip_entry_is_flagged():
    absent = {"updates": [{"package-ecosystem": "pip", "directory": "/", "groups": {"all-dependencies": {}}}]}
    assert misplaced_groups(absent, lambda d: True) == ["/"]
    after = {
        "updates": [
            {"package-ecosystem": "pip", "directory": "/", "groups": {"all-dependencies": {}, "schema-types": {}}}
        ]
    }
    assert misplaced_groups(after, lambda d: True) == ["/"]


def test_contrast_group_absent_from_uv_entry_is_flagged():
    absent = {"updates": [{"package-ecosystem": "uv", "directory": "/m", "groups": {"all-dependencies": {}}}]}
    assert misplaced_groups(absent, lambda d: True) == ["/m"]


def test_contrast_group_under_github_actions_is_flagged():
    wrong = {
        "updates": [
            {"package-ecosystem": "pip", "directory": "/", "groups": {"schema-types": {}, "all-dependencies": {}}},
            {"package-ecosystem": "github-actions", "directory": "/gh", "groups": {"schema-types": {}}},
        ]
    }
    assert misplaced_groups(wrong, lambda d: True) == []
    assert misplaced_outside_python(wrong) == ["/gh"]
