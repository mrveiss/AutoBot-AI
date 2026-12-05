# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The packages that shape the generated OpenAPI/API types are exact-pinned in constraints/shared.txt (#22726)."""

from __future__ import annotations

import re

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
