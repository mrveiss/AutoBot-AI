# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every place a field-sealed value is stored is registered for re-sealing after a root-key rotation (#20744).

The scan reads the production tree for calls of the field-seal functions (the behaviour, not one symbol) and fails
when a file makes a call the registry does not list, so a new ``fe1.`` store site cannot be added unnoticed.
"""

import ast
import os
import pathlib

from autobot_shared.testfile_names import is_test_filename
from services import field_reseal_sites as sites

_REPO = pathlib.Path(__file__).resolve().parents[2]
#: Every public way to produce an ``fe1.`` value (``encrypt_sso_config`` seals through ``seal_tagged``).
_SEAL_CALLS = frozenset({"seal_field", "encrypt_field", "seal_tagged", "encrypt_sso_config"})
#: The implementation of the seal functions themselves: calls inside it are the chain, not a store site.
_IMPLEMENTATION = frozenset({"autobot_shared/field_encryption.py", "autobot_shared/secrets_envelope.py"})
_SKIP_DIRS = frozenset({"node_modules", ".venv", "venv", ".git", "__pycache__", ".worktrees", "site-packages"})


def _is_production(path: pathlib.Path) -> bool:
    rel = path.relative_to(_REPO)
    if _SKIP_DIRS & set(rel.parts) or "tests" in rel.parts or is_test_filename(path.name, include_js=False):
        return False
    return rel.as_posix() not in _IMPLEMENTATION


def _call_name(node: ast.Call, aliases: dict[str, str]) -> str:
    """The seal function a call reaches, resolving ``from x import seal_tagged as seal`` back to its real name."""
    func = node.func
    name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
    return aliases.get(name, name)


def _seal_aliases(tree: ast.AST) -> dict[str, str]:
    """``{local alias: seal function}`` for every ``from .. import <seal function> as <alias>`` in the file."""
    return {
        alias.asname: alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.asname and alias.name in _SEAL_CALLS
    }


def _count_seal_calls(source: str) -> int:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return 0
    aliases = _seal_aliases(tree)
    return sum(1 for node in ast.walk(tree) if isinstance(node, ast.Call) and _call_name(node, aliases) in _SEAL_CALLS)


def _seal_calls_in(path: pathlib.Path) -> int:
    try:
        return _count_seal_calls(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return 0


def _scan() -> dict[str, int]:
    found = {}
    for root, dirs, files in os.walk(_REPO):  # pruned walk: never descends into a dependency tree
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        for name in files:
            path = pathlib.Path(root, name)
            if name.endswith(".py") and _is_production(path) and (count := _seal_calls_in(path)):
                found[path.relative_to(_REPO).as_posix()] = count
    return found


def test_the_scan_finds_the_registered_sealers_and_nothing_else():
    assert _scan() == dict(sites.SEALER_CALLS), (
        "a production file seals a field value that is not registered in services/field_reseal_sites.py "
        "(or a registered one no longer does): add the store site to FIELD_SITES and SEALER_CALLS so the "
        "re-seal after a root-key rotation covers it"
    )


def test_the_scan_is_not_vacuous():
    assert len(_scan()) >= 4, "the scan found almost nothing: it is broken, not a pass"


def test_every_site_names_a_registered_sealer_and_every_sealer_has_a_site():
    assert {site.sealer for site in sites.FIELD_SITES} == set(sites.SEALER_CALLS)


def test_site_names_are_unique_and_every_location_is_named():
    names = sites.site_names()
    assert len(names) == len(set(names))
    assert all(site.location and site.store for site in sites.FIELD_SITES)


def test_a_site_this_backend_cannot_reseal_says_why():
    skipped = [s for s in sites.FIELD_SITES if not s.resealable]
    assert [s.name for s in skipped] == ["sso_provider_config"] and skipped[0].reseal_note
    assert "sso_provider_config" not in sites.resealable_names()


def test_a_seal_call_through_an_import_alias_is_counted():
    aliased = "from autobot_shared.field_encryption import seal_field as seal\nseal(value, context=c)\n"
    assert _count_seal_calls(aliased) == 1
    assert _count_seal_calls("from x import seal_tagged as s\nfrom y import encrypt_field as e\ns(a)\ne(b)\n") == 2
    assert _count_seal_calls("import autobot_shared.field_encryption as fe\nfe.seal_field(v)\n") == 1  # attribute form
    assert _count_seal_calls("from x import other as seal_field_helper\nseal_field_helper(v)\n") == 0
