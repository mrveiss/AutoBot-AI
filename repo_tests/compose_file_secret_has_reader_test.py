# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Every ``*_FILE`` variable a compose file sets has a reader in the code (#19368).

The hardened overlay mounted ``slm_jwt_secret`` and set ``SLM_JWT_SECRET_FILE`` while nothing read
it: the operator believed a secret was applied that never was. A ``*_FILE`` variable is only a
promise if some non-test source (``.py`` or ``.sh``) names it, so one with no reader fails here and
names the variable and the compose file that sets it.

A reader is an env ACCESS of the name (``os.getenv``, ``os.environ``, ``environ.get``), a settings-field
alias (``alias=`` / ``validation_alias=``) or a ``read_secret_file`` call; a quoted name in a registry call
(``_register("X_FILE", ...)``, ``env_registry*.py``) is documentation, not a reader. The guard reads
``services.*.environment`` only: a ``*_FILE`` set under ``env_file`` or ``command`` is outside it. Besides
the shared compose enumeration it also reads ``_EXTRA_COMPOSE`` (the smoke stack), which the other compose
guards deliberately do not widen to.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Mapping
from pathlib import Path

import pytest
from repo_tests._compose_files import COMPOSE_FILES, load_yaml_mapping
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.testfile_names import is_test_filename
from tools.lint._comment_syntax import code_lines
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOT = repo_root()
_FILE_VAR = re.compile(r"^[A-Z][A-Z0-9_]*_FILE$")
_READER_PATTERNS = ("*.py", "*.sh")
#: Service code, where a ``*_FILE`` variable a container is given gets read. A reader outside these is not
#: credited, so narrowing can only add orphans, never hide one.
_READER_ROOTS = (
    "autobot-backend",
    "autobot-browser-worker",
    "autobot-infrastructure",
    "autobot-npu-worker",
    "autobot-slm-backend",
    "autobot-tts-worker",
    "autobot_shared",
    "docker",
)
#: Set by the hardened overlay on #19368: the two that motivated the guard must stay in the population.
_REQUIRED = {"SLM_ADMIN_PASSWORD_FILE", "SLM_JWT_SECRET_FILE", "AUTOBOT_JWT_SECRET_FILE"}
#: Compose files outside ``COMPOSE_FILE_PATTERNS``; widening that would pull the smoke stack into the other guards.
_EXTRA_COMPOSE = (".github/smoke/*.yml",)
#: The registry modules list names for documentation; a quoted name there reads nothing.
_NOT_READERS = re.compile(r"(^|/)env_registry[^/]*\.py$")


def file_vars(compose: Mapping) -> set[str]:
    """Every ``*_FILE`` environment variable any service of the parsed compose mapping sets."""
    found: set[str] = set()
    for service in (compose.get("services") or {}).values():
        env = (service or {}).get("environment") or {}
        names = env.keys() if isinstance(env, dict) else (str(item).split("=", 1)[0] for item in env)
        found.update(name for name in names if _FILE_VAR.match(name))
    return found


def _docstring_lines(tree: ast.AST) -> set[int]:
    """1-based line numbers covered by a module, class or function docstring in *tree*."""
    lines: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        first = node.body[0] if node.body else None
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
            lines.update(range(first.lineno, (first.end_lineno or first.lineno) + 1))
    return lines


def _code_text(path: str, text: str) -> str:
    """*text* without comments (whole-line and trailing) and, for ``.py``, without docstrings.

    Reuses ``tools.lint._comment_syntax.code_lines`` (#17941) for the comments; docstrings are found with ``ast``.
    """
    if path.endswith(".py"):
        try:
            doc = _docstring_lines(ast.parse(text))
        except SyntaxError:
            doc = set()
        text = "\n".join("" if n in doc else line for n, line in enumerate(text.splitlines(), 1))
    return "\n".join(line.text for line in code_lines(text, name=path, strip_trailing=True))


def readers(name: str, sources: Mapping[str, str]) -> list[str]:
    """The paths in *sources* (path -> text) that READ *name*: an env access, a field alias, a shell expansion.

    The name must be the ACCESSED key (first argument or subscript), so a default value equal to it does not count.
    A comment, a docstring or a registry entry is not a reader.
    """
    n = re.escape(name)
    access = r"(?:getenv\(|environ\.get\(|environ\[|alias\s*=\s*|read_secret_file\()\s*"
    pattern = re.compile(rf"{access}[\"']{n}[\"']|\$\{{?{n}\b")
    return [
        path
        for path, text in sources.items()
        if not _NOT_READERS.search(path) and pattern.search(_code_text(path, text))
    ]


def _reader_paths(root: Path) -> list[str]:
    """Non-test ``.py``/``.sh`` files under ``_READER_ROOTS``; ``[]`` on an empty tree, so the floor fires."""
    patterns = [f"{top}/{pattern}" for top in _READER_ROOTS for pattern in _READER_PATTERNS]
    try:
        paths = tracked_paths(root, *patterns)
    except EmptyEnumeration:
        return []
    return [rel for rel in paths if not is_test_filename(Path(rel).name)]


READERS = declare(
    "compose-file-secret-readers",
    discover=_reader_paths,
    floor=4304,  # mid-window: population 4529, window (4079, 4529); pins until it lands (#19676)
    growth=450,  # ~10%: ordinary growth between repins must not turn an unrelated PR red
    what="non-test .py/.sh service sources that may read a compose *_FILE variable",
    roots=_READER_ROOTS,
)


def _reader_sources() -> dict[str, str]:
    """``READERS``' files, path -> text; ``completed()`` counts only the ones actually read."""
    sources: dict[str, str] = {}
    for rel in READERS.examined(_ROOT):
        try:
            sources[rel] = (_ROOT / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
    READERS.completed(list(sources))
    return sources


def _compose_paths() -> list[str]:
    """The shared compose enumeration plus ``_EXTRA_COMPOSE`` files that declare ``services:``."""
    paths = set(COMPOSE_FILES.examined(_ROOT))
    for pattern in _EXTRA_COMPOSE:
        try:
            found = tracked_paths(_ROOT, pattern)
        except EmptyEnumeration:
            continue
        paths.update(rel for rel in found if "services" in load_yaml_mapping(_ROOT / rel))
    return sorted(paths)


def _declared() -> dict[str, list[str]]:
    """``*_FILE`` variable -> the compose files that set it."""
    declared: dict[str, list[str]] = {}
    for rel in _compose_paths():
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


def test_control_a_registry_entry_is_not_a_reader():
    registry = '_register("X_FILE", str, "", "doc", "slm")\nREG = {"X_FILE": 1}'
    assert readers("X_FILE", {"autobot_shared/env_registry_npu.py": registry}) == []
    assert readers("X_FILE", {"b.py": '_register("X_FILE", str, "", "doc", "slm")'}) == []


def test_control_alias_and_read_secret_file_are_readers():
    assert readers("X_FILE", {"a.py": 'f: str = Field("", validation_alias="X_FILE")'}) == ["a.py"]
    assert readers("X_FILE", {"a.py": 'read_secret_file("X_FILE", path)'}) == ["a.py"]
    assert readers("X_FILE", {"a.py": 'x = os.environ["X_FILE"]'}) == ["a.py"]


def test_control_compose_merge_tags_load(tmp_path):
    override = tmp_path / "compose.override.yml"
    override.write_text(
        "services:\n  web:\n    ports: !reset []\n    environment: !override\n      X_FILE: /run/secrets/x\n",
        encoding="utf-8",
    )
    assert file_vars(load_yaml_mapping(override)) == {"X_FILE"}


def test_control_a_default_equal_to_the_name_is_not_a_reader():
    assert readers("ORPHAN_FILE", {"a.py": 'os.environ.get("OTHER", "ORPHAN_FILE")'}) == []
    assert readers("ORPHAN_FILE", {"a.py": 'os.getenv("OTHER", "ORPHAN_FILE")'}) == []
    assert readers("ORPHAN_FILE", {"a.py": 'os.environ.get("ORPHAN_FILE", "")'}) == ["a.py"]


def test_control_a_commented_access_is_not_a_reader():
    assert readers("ORPHAN_FILE", {"a.sh": '# cat "${ORPHAN_FILE}"\nx=1'}) == []
    assert readers("ORPHAN_FILE", {"a.sh": "x=1  # ${ORPHAN_FILE}"}) == []
    assert readers("ORPHAN_FILE", {"a.py": '# os.getenv("ORPHAN_FILE")\nx = 1'}) == []
    assert readers("ORPHAN_FILE", {"a.py": 'x = 1  # os.getenv("ORPHAN_FILE")'}) == []
    assert readers("ORPHAN_FILE", {"a.py": '"""Reads os.getenv("ORPHAN_FILE")."""\nx = 1'}) == []
    assert readers("ORPHAN_FILE", {"a.py": 'x = os.getenv("ORPHAN_FILE")  # real'}) == ["a.py"]
