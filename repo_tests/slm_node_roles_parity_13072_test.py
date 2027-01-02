# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The SLM app's ``NodeRole`` union names the roles of the backend's role registry (#13072).

``role_name`` is a plain string in the SLM's models, so the generated API types carry no list and the
app writes its own. ``NODE_ROLE_METADATA`` needs no check here: as a ``Record<NodeRole, ...>`` the type
check already holds it to the union.
"""

import ast
import re

from repo_tests._paths import repo_root

from tools.lint._parse_cache import parse

_ROOT = repo_root()
_REGISTRY = _ROOT / "autobot-slm-backend" / "services" / "role_registry.py"
_TYPES = _ROOT / "autobot-slm-frontend" / "src" / "types" / "slm.ts"


def _registry_roles(source: str) -> set[str]:
    """The ``name`` of every dict that also has a ``display_name``: a role entry (not imported: it needs the DB)."""
    names = set()
    for node in ast.walk(parse(source, str(_REGISTRY))):
        if not isinstance(node, ast.Dict):
            continue
        fields = {k.value: v for k, v in zip(node.keys, node.values) if isinstance(k, ast.Constant)}
        if "display_name" in fields and isinstance(fields.get("name"), ast.Constant):
            names.add(fields["name"].value)
    return names


def _app_roles(source: str) -> set[str]:
    union = re.search(r"export type NodeRole =((?:\s*\|\s*'[^'\n]+')+)", source)
    assert union, f"NodeRole is no longer a union of literals in {_TYPES.name}"
    return set(re.findall(r"'([^']+)'", union.group(1)))


def _differences(registry: str, types: str) -> tuple[list[str], list[str]]:
    """``(roles the app lacks, roles the app has and the registry does not)``."""
    backend, app = _registry_roles(registry), _app_roles(types)
    return sorted(backend - app), sorted(app - backend)


def test_the_app_names_exactly_the_registry_roles() -> None:
    registry = _REGISTRY.read_text(encoding="utf-8")
    assert len(_registry_roles(registry)) >= 20, "the registry reader sees too few roles; fix the reader"
    missing, extra = _differences(registry, _TYPES.read_text(encoding="utf-8"))
    assert (missing, extra) == ([], []), f"NodeRole in slm.ts lacks {missing} and has unknown {extra}"


def test_a_role_on_one_side_only_is_reported() -> None:
    registry = 'R = [{"name": "backend", "display_name": "B"}, {"name": "docker", "display_name": "D"}]\n'
    types = "export type NodeRole =\n  | 'backend'\n  | 'ghost'\n"
    assert _differences(registry, types) == (["docker"], ["ghost"])
