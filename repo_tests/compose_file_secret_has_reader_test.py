# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Every ``*_FILE`` variable a compose file sets has a reader in the code (#19368).

The hardened overlay mounted ``slm_jwt_secret`` and set ``SLM_JWT_SECRET_FILE`` while nothing read
it: the operator believed a secret was applied that never was. A ``*_FILE`` variable is only a
promise if some non-test source (``.py`` or ``.sh``) names it, so one with no reader fails here and
names the variable and the compose file that sets it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

import pytest
from repo_tests._compose_files import COMPOSE_FILES, load_yaml_mapping
from repo_tests._paths import repo_root

from autobot_shared.testfile_names import is_test_filename
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOT = repo_root()
_FILE_VAR = re.compile(r"^[A-Z][A-Z0-9_]*_FILE$")
_READER_PATTERNS = ("*.py", "*.sh")
#: Set by the hardened overlay on #19368: the two that motivated the guard must stay in the population.
_REQUIRED = {"SLM_ADMIN_PASSWORD_FILE", "SLM_JWT_SECRET_FILE"}


def file_vars(compose: Mapping) -> set[str]:
    """Every ``*_FILE`` environment variable any service of the parsed compose mapping sets."""
    found: set[str] = set()
    for service in (compose.get("services") or {}).values():
        env = (service or {}).get("environment") or {}
        names = env.keys() if isinstance(env, dict) else (str(item).split("=", 1)[0] for item in env)
        found.update(name for name in names if _FILE_VAR.match(name))
    return found


def readers(name: str, sources: Mapping[str, str]) -> list[str]:
    """The paths in *sources* (path -> text) that READ *name*: a quoted literal or an env access.

    A bare mention (a comment, a docstring sentence) is not a reader.
    """
    n = re.escape(name)
    pattern = re.compile(rf"[\"']{n}[\"']|os\.environ\b[^\n]*(?<![A-Za-z0-9_]){n}(?![A-Za-z0-9_])|\$\{{?{n}\b")
    return [path for path, text in sources.items() if pattern.search(text)]


def _reader_sources() -> dict[str, str]:
    """Non-test ``.py``/``.sh`` sources outside ``repo_tests``, path -> text."""
    sources: dict[str, str] = {}
    for pattern in _READER_PATTERNS:
        try:
            paths = tracked_paths(_ROOT, pattern)
        except EmptyEnumeration:
            continue
        for rel in paths:
            if rel.startswith("repo_tests/") or is_test_filename(Path(rel).name):
                continue
            try:
                sources[rel] = (_ROOT / rel).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
    return sources


def _declared() -> dict[str, list[str]]:
    """``*_FILE`` variable -> the compose files that set it."""
    declared: dict[str, list[str]] = {}
    for rel in COMPOSE_FILES.examined(_ROOT):
        for name in file_vars(load_yaml_mapping(_ROOT / rel)):
            declared.setdefault(name, []).append(rel)
    return declared


def test_every_compose_file_variable_has_a_reader():
    declared = _declared()
    assert _REQUIRED <= declared.keys(), f"the #19368 variables left the population: {_REQUIRED - declared.keys()}"
    sources = _reader_sources()
    orphans = {name: files for name, files in sorted(declared.items()) if not readers(name, sources)}
    assert not orphans, f"compose *_FILE variables nothing reads (wire a reader or drop the variable): {orphans}"


def test_control_a_variable_with_no_reader_is_found():
    compose = {"services": {"web": {"environment": {"NOBODY_READS_THIS_FILE": "/run/secrets/x", "PLAIN": "1"}}}}
    assert file_vars(compose) == {"NOBODY_READS_THIS_FILE"}
    assert readers("NOBODY_READS_THIS_FILE", {"a.py": "os.getenv('OTHER_FILE')"}) == []


def test_control_list_form_and_a_reader_are_recognised():
    compose = {"services": {"web": {"environment": ["DB_PASSWORD_FILE=/run/secrets/db", "BARE_FILE", "X=1"]}}}
    assert file_vars(compose) == {"DB_PASSWORD_FILE", "BARE_FILE"}
    assert readers("DB_PASSWORD_FILE", {"a.py": "os.getenv('DB_PASSWORD_FILE')"}) == ["a.py"]


@pytest.mark.parametrize("text", ["XDB_PASSWORD_FILE", "DB_PASSWORD_FILE_PATH"])
def test_control_a_longer_name_is_not_a_reader(text):
    assert readers("DB_PASSWORD_FILE", {"a.py": text}) == []


def test_control_a_comment_mention_is_not_a_reader():
    assert readers("DB_PASSWORD_FILE", {"a.py": "# DB_PASSWORD_FILE is read elsewhere\nx = 1"}) == []
    assert readers("DB_PASSWORD_FILE", {"a.sh": 'cat "${DB_PASSWORD_FILE}"'}) == ["a.sh"]
