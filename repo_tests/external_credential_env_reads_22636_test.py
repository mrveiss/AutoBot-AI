# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No external-service credential is read from the environment outside the vault resolver (#22636, #23408).

Owner rule 2026-12-19: every external service AutoBot connects to uses the secrets-manager module. A
credential resolves through ``services.provider_key_vault.resolve_provider_key`` / ``LazyProviderKey``;
env is only a migration source, imported through ``/admin/provider-keys/env-keys`` with human approval.

An external credential name is any name in ``VAULT_RESOLVED_CREDENTIAL_NAMES`` (read from
``services/provider_key_names.py``), any name in ``PENDING_CREDENTIAL_NAMES`` (not vaulted yet, each tagged with
the family issue that vaults it), or any name of a provider-credential shape (``_SHAPE``: ``*_API_KEY``,
``*_API_TOKEN``, ``*_BOT_TOKEN``, ``*_TOKEN_ID``, ``*_TOKEN_SECRET``, ``HF_TOKEN``; ``AUTOBOT_*`` excluded).
The guard fails on any production ``os.getenv(NAME)``, ``os.environ.get(NAME)``, ``os.environ.setdefault(NAME, ...)``
or ``os.environ[NAME]`` read outside the resolver module, including a read passed to ``resolve_provider_key`` as
its fallback, and through an alias (``from os import getenv as g``). ``NAME`` is a string literal or a name bound
to one in the same file. Today's offenders are the frozen, shrink-only baseline in
``external_credential_env_reads_baseline_22636.py``: a new offender fails, and so does a baseline row that no
longer matches (remove it, with the fix).

This guard supersedes ``provider_key_env_reads_route_through_vault_18094_test`` (removed, #23408): it has the same
scan, matcher and shape rule, over more roots. It differs on one point on purpose: 18094 allowed
``resolve_provider_key(NAME, os.getenv(NAME))``, but under #22636 env is only a migration source, so a routed
``os.getenv`` fallback is still a production env read and is a baseline row until its family removes it.

Stated boundary, not a clean result: a name reached through an attribute (``self._env``), a loop variable or an
f-string is out of reach of a literal scan (the speech base class reads ``self._api_key_env``).
"""

from __future__ import annotations

import ast
import functools
import importlib.util
import re
from collections import Counter
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import base_file_present, base_table, raised_entries
from repo_tests._reach import declare
from repo_tests.external_credential_env_reads_baseline_22636 import BASELINE, PENDING_CREDENTIAL_NAMES

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOTS = ("autobot-backend", "autobot-slm-backend", "autobot_shared", "plugins")
_RESOLVER = "autobot-backend/services/provider_key_vault.py"
_NAMES_MODULE = "autobot-backend/services/provider_key_names.py"
_READ_METHODS = frozenset({"get", "setdefault"})
#: Provider-credential name shape (absorbed from the #18094 guard); ``AUTOBOT_*`` are platform names, not provider keys.
_SHAPE = re.compile(r"^(?!AUTOBOT_)[A-Z0-9_]+_(API_KEY|API_TOKEN|BOT_TOKEN|TOKEN_ID|TOKEN_SECRET)$|^HF_TOKEN$")
_FAMILY_ISSUE = re.compile(r"^#(2340[9]|2341[0-4]|22636)$")


def _terminal(node: ast.AST) -> str:
    return getattr(node, "attr", getattr(node, "id", ""))


def _string_bindings(tree: ast.AST) -> dict[str, str]:
    """``NAME = "literal"`` / ``NAME: str = "literal"`` bindings so a constant name resolves."""
    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        is_const = isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Constant)
        if is_const and isinstance(node.value.value, str):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            bound.update({t.id: node.value.value for t in targets if isinstance(t, ast.Name)})
    return bound


def _os_aliases(tree: ast.AST) -> tuple[frozenset[str], frozenset[str]]:
    """Local names for ``os.getenv`` and ``os.environ`` (``from os import getenv as g``)."""
    getenvs, environs = {"getenv"}, {"environ"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "os":
            for alias in node.names:
                {"getenv": getenvs, "environ": environs}.get(alias.name, set()).add(alias.asname or alias.name)
    return frozenset(getenvs), frozenset(environs)


def _literal(node: ast.AST, bound: dict[str, str]) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return bound.get(node.id, "") if isinstance(node, ast.Name) else ""


def _read_name(node: ast.AST, bound: dict[str, str], aliases: tuple[frozenset[str], frozenset[str]]) -> str:
    """The name an env read asks for, or ``""`` when *node* is not an env read."""
    getenvs, environs = aliases
    if isinstance(node, ast.Call) and node.args:
        func = node.func
        if isinstance(func, ast.Name):
            return _literal(node.args[0], bound) if func.id in getenvs else ""
        if isinstance(func, ast.Attribute):
            is_environ = func.attr in _READ_METHODS and _terminal(func.value) in environs
            return _literal(node.args[0], bound) if func.attr == "getenv" or is_environ else ""
    if isinstance(node, ast.Subscript) and _terminal(node.value) in environs and isinstance(node.ctx, ast.Load):
        return _literal(node.slice, bound)
    return ""


def credential_reads(rel: str, source: str, names: frozenset[str]) -> Counter[str]:
    """``NAME -> count`` of external-credential env reads in *source*; the resolver module reads freely.

    A name is external when it is in *names* or has a provider-credential shape (``_SHAPE``).
    """
    if rel == _RESOLVER:
        return Counter()
    tree = parse_cache.parse(source)
    bound, aliases = _string_bindings(tree), _os_aliases(tree)
    found = (_read_name(node, bound, aliases) for node in ast.walk(tree))
    return Counter(n for n in found if n and (n in names or _SHAPE.match(n)))


def _vaulted_names(root: Path) -> frozenset[str]:
    """``VAULT_RESOLVED_CREDENTIAL_NAMES``, loaded from the pure-data names module (no package import)."""
    spec = importlib.util.spec_from_file_location("_provider_key_names_22636", root / _NAMES_MODULE)
    assert spec is not None and spec.loader is not None, f"cannot load {_NAMES_MODULE}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return frozenset(module.VAULT_RESOLVED_CREDENTIAL_NAMES)


def _is_source_python(rel: str) -> bool:
    return rel.endswith(".py") and not is_test_filename(rel) and "/tests/" not in rel


def _source_population(root: Path) -> list[str]:
    try:
        return [rel for rel in tracked_paths(root, *_ROOTS) if _is_source_python(rel)]
    except EmptyEnumeration:
        return []


def _all_python(root: Path) -> int:
    try:
        return sum(1 for rel in tracked_paths(root, *_ROOTS) if rel.endswith(".py"))
    except EmptyEnumeration:
        return 0


#: ``reference``/``min_fraction`` rather than ``growth``: non-test source is 4125 of 7967 tracked ``.py`` under the
#: roots = 0.518 (measured 2026-12-19). 0.45 turns red below ~3585 files (540 fewer, a 13% narrower sweep) and leaves
#: the test-file share room to drift without a false red.
REACH = declare(
    "external-credential-env-reads",
    discover=_source_population,
    reference=_all_python,
    min_fraction=0.45,
    what="non-test python source",
    roots=_ROOTS,
)


@functools.lru_cache(maxsize=1)
def _offenders() -> dict[str, int]:
    root = repo_root()
    names = _vaulted_names(root) | frozenset(PENDING_CREDENTIAL_NAMES)
    assert len(names) >= 30, f"FIX THE SWEEP: only {len(names)} credential names loaded"
    found: dict[str, int] = {}
    for rel in REACH.examined(root):
        source = (root / rel).read_text(encoding="utf-8")
        if "environ" in source or "getenv" in source:
            found.update({f"{rel}::{n}": c for n, c in credential_reads(rel, source, names).items()})
    return found


def test_no_new_external_credential_env_read() -> None:
    new = {k: c for k, c in _offenders().items() if c > BASELINE.get(k, 0)}
    assert not new, (
        f"#22636: {new} read an external credential from the environment. Resolve it through "
        "`resolve_provider_key` / `LazyProviderKey` (services.provider_key_vault); do not add a baseline row."
    )


def test_every_baseline_row_still_matches_a_read() -> None:
    stale = {k: c for k, c in BASELINE.items() if _offenders().get(k, 0) < c}
    assert not stale, f"#22636: {stale} no longer read what the baseline says; shrink the baseline"


def test_every_pending_name_is_tagged_and_not_yet_vaulted() -> None:
    vaulted = _vaulted_names(repo_root())
    assert not (vaulted & set(PENDING_CREDENTIAL_NAMES)), "a vaulted name leaves the pending list"
    assert all(_FAMILY_ISSUE.match(issue) for issue in PENDING_CREDENTIAL_NAMES.values())


def test_the_baseline_was_not_raised_against_the_base() -> None:
    this = ("repo_tests/external_credential_env_reads_baseline_22636.py",)
    if not base_file_present(repo_root(), this):
        return  # the baseline is new at this base; nothing to compare against yet
    raised = raised_entries(BASELINE, base_table(repo_root(), this, "BASELINE"))
    assert not raised, f"BASELINE rose against the base (#22636); it only goes down: {raised}"


def test_the_pending_names_did_not_grow_against_the_base() -> None:
    this = ("repo_tests/external_credential_env_reads_baseline_22636.py",)
    if not base_file_present(repo_root(), this):
        return
    base = base_table(repo_root(), this, "PENDING_CREDENTIAL_NAMES")
    added = sorted(set(PENDING_CREDENTIAL_NAMES) - set(base))
    assert not added, f"PENDING_CREDENTIAL_NAMES grew against the base (#22636); it only shrinks: {added}"


_NAMES = frozenset({"DEEPGRAM_API_KEY", "OPENAI_API_KEY"})
_PLANT = "import os\nk = os.getenv('DEEPGRAM_API_KEY')\n"


@pytest.mark.parametrize(
    ("label", "rel", "source", "expected"),
    [
        ("planted getenv in production code", "autobot-backend/x.py", _PLANT, {"DEEPGRAM_API_KEY": 1}),
        ("same read in the resolver module", _RESOLVER, _PLANT, {}),
        ("environ.get", "a.py", "k = os.environ.get('OPENAI_API_KEY', '')\n", {"OPENAI_API_KEY": 1}),
        ("environ.setdefault", "a.py", "os.environ.setdefault('OPENAI_API_KEY', 'x')\n", {"OPENAI_API_KEY": 1}),
        ("environ subscript", "a.py", "k = os.environ['DEEPGRAM_API_KEY']\n", {"DEEPGRAM_API_KEY": 1}),
        ("environ store is a write", "a.py", "os.environ['DEEPGRAM_API_KEY'] = 'v'\n", {}),
        ("bare getenv import", "a.py", "k = getenv('DEEPGRAM_API_KEY')\n", {"DEEPGRAM_API_KEY": 1}),
        ("constant bound to the name", "a.py", "N = 'DEEPGRAM_API_KEY'\nk = os.getenv(N)\n", {"DEEPGRAM_API_KEY": 1}),
        ("routed fallback still counts", "a.py", "r('K', os.getenv('OPENAI_API_KEY'))\n", {"OPENAI_API_KEY": 1}),
        ("aliased getenv", "a.py", "from os import getenv as g\nk = g('DEEPGRAM_API_KEY')\n", {"DEEPGRAM_API_KEY": 1}),
        ("aliased environ", "a.py", "from os import environ as e\nk = e['OPENAI_API_KEY']\n", {"OPENAI_API_KEY": 1}),
        ("annotated constant", "a.py", "N: str = 'DEEPGRAM_API_KEY'\nk = os.getenv(N)\n", {"DEEPGRAM_API_KEY": 1}),
        ("shape-matching name in no set", "a.py", "k = os.getenv('FOO_API_KEY')\n", {"FOO_API_KEY": 1}),
        ("a platform name", "a.py", "k = os.getenv('AUTOBOT_FOO_API_KEY')\n", {}),
        ("a comment", "a.py", "# os.getenv('DEEPGRAM_API_KEY')\nx = 1\n", {}),
        ("a docstring", "a.py", '"""os.getenv("DEEPGRAM_API_KEY")"""\n', {}),
        ("a non-credential name", "a.py", "k = os.getenv('HOME')\n", {}),
        ("a dict get", "a.py", "k = headers.get('DEEPGRAM_API_KEY')\n", {}),
    ],
)
def test_the_matcher_reports_reads_not_mentions(label: str, rel: str, source: str, expected: dict[str, int]) -> None:
    assert dict(credential_reads(rel, source, _NAMES)) == expected, label


def test_the_test_filename_rule_excludes_tests() -> None:
    assert not _is_source_python("autobot-backend/x_test.py") and _is_source_python("autobot-backend/x.py")
