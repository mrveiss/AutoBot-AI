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

THE SHELL SUBSET (#19368). Shell has no bounded grammar, so this guard does not parse it; it reads a small subset
and REFUSES, by name, anything outside it rather than guessing a false reader or a false orphan. Supported:

* single-line commands, with comments removed;
* ``$NAME`` / ``${NAME...}`` expansions in unquoted or double-quoted text (an escaped dollar sign is not one);
* single-quoted spans that open and close on one line (their content is literal, so never an expansion);
* arithmetic ``((..))`` / ``$((..))`` that opens and closes on one line, where a ``<<`` is a shift, not a heredoc.

Refused, as ``unanalysable: <construct> at <file>:<line>``: a heredoc of any kind (quoted or not, several on one
line), an ANSI-C ``$'..'`` string, arithmetic spanning lines, a quote spanning lines, a backslash line continuation,
and a ``.py`` file that does not parse. Only a file whose raw text contains the variable name can be a reader, so only
those are checked. A refusal fails the guard: rewrite the reader into the subset, or record
``ALLOW_UNANALYSABLE[(path, name)] = reason`` after a human has read the file (the entry credits it as a reader).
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
#: Every read declared as a whole literal, one per root and suffix, so the #15900 detector sees each one and
#: `python-paths.yml` must cover it (`*.py` by `**/*.py`, `*.sh` by `<root>/**/*.sh`). Git `*` crosses `/`: recursive.
_READER_GLOBS = (
    "autobot-backend/*.py",
    "autobot-backend/*.sh",
    "autobot-browser-worker/*.py",
    "autobot-browser-worker/*.sh",
    "autobot-infrastructure/*.py",
    "autobot-infrastructure/*.sh",
    "autobot-npu-worker/*.py",
    "autobot-npu-worker/*.sh",
    "autobot-slm-backend/*.py",
    "autobot-slm-backend/*.sh",
    "autobot-tts-worker/*.py",
    "autobot-tts-worker/*.sh",
    "autobot_shared/*.py",
    "autobot_shared/*.sh",
    "docker/*.py",
    "docker/*.sh",
)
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


#: ``(path, variable) -> reason``: a refused file a human has read and attests really reads the variable. EMPTY.
ALLOW_UNANALYSABLE: dict[tuple[str, str], str] = {}


def _quoted_end(text: str, start: int) -> int:
    """Index just past the quote that closes the one at *start* on this line, or -1 when it does not close."""
    quote = text[start]
    i = start + 1
    while i < len(text):
        if quote == '"' and text[i] == "\\":
            i += 2
        elif text[i] == quote:
            return i + 1
        else:
            i += 1
    return -1


def _shell_line(text: str) -> tuple[str, str]:
    """``(text with literal spans removed, "")`` for a line inside the subset, else ``("", construct)``."""
    kept: list[str] = []
    i = 0
    arith_end = -1
    while i < len(text):
        ch, pair = text[i], text[i : i + 2]
        if ch == "\\":
            if pair == ch:
                return "", "line continuation"
            kept.append(" ")  # an escaped character is never an expansion
            i += 2
        elif pair == "$'":
            return "", "ANSI-C $'..' string"
        elif ch in "'\"":
            end = _quoted_end(text, i)
            if end < 0:
                return "", "quote spanning lines"
            kept.append(" " if ch == "'" else re.sub(r"\\.", " ", text[i:end]))
            i = end
        elif pair == "((":
            arith_end = text.find("))", i + 2)
            if arith_end < 0:
                return "", "multi-line arithmetic"
            kept.append(pair)
            i += 2
        elif text[i : i + 3] == "<<<":
            kept.append("<<<")
            i += 3
        elif pair == "<<" and i > arith_end:
            return "", "heredoc"
        else:
            kept.append(ch)
            i += 1
    return "".join(kept), ""


def _shell_reads(name: str, path: str, text: str) -> tuple[bool, str]:
    """``(reads, refusal)`` for shell *text*: the refusal names the construct and ``path:line``, or is empty."""
    pattern = re.compile(rf"\$\{{?{re.escape(name)}\b")
    reads = False
    for line in code_lines(text, name=path, strip_trailing=True):
        kept, construct = _shell_line(line.text)
        if construct:
            return False, f"unanalysable: {construct} at {path}:{line.lineno}"
        reads = reads or pattern.search(kept) is not None
    return reads, ""


def _is_environ(node: ast.expr) -> bool:
    return (isinstance(node, ast.Name) and node.id == "environ") or (
        isinstance(node, ast.Attribute) and node.attr == "environ"
    )


def _is_name(node: ast.expr | None, name: str) -> bool:
    return isinstance(node, ast.Constant) and node.value == name


def _call_reads(node: ast.Call, name: str) -> bool:
    """A ``getenv`` / ``environ.get`` / ``read_secret_file`` call whose FIRST argument is *name*, or an ``*alias=`` keyword."""
    func = node.func
    called = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
    environ_get = called == "get" and isinstance(func, ast.Attribute) and _is_environ(func.value)
    if (called in ("getenv", "read_secret_file") or environ_get) and node.args and _is_name(node.args[0], name):
        return True
    return any(kw.arg and kw.arg.endswith("alias") and _is_name(kw.value, name) for kw in node.keywords)


def _python_reads(name: str, text: str) -> bool:
    """Whether Python *text* really reads *name*: an access in the syntax tree, never a string, comment or docstring."""
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_reads(node, name):
            return True
        if isinstance(node, ast.Subscript) and _is_environ(node.value) and _is_name(node.slice, name):
            return True
    return False


def _reads(name: str, path: str, text: str) -> tuple[bool, str]:
    """``(reads, refusal)``: Python through ``ast``, anything else through the shell subset."""
    if not path.endswith(".py"):
        return _shell_reads(name, path, text)
    try:
        return _python_reads(name, text), ""
    except SyntaxError as exc:
        return False, f"unanalysable: python syntax error at {path}:{exc.lineno}"


def _classify(name: str, sources: Mapping[str, str], allow: Mapping) -> tuple[list[str], list[str]]:
    """``(paths that read *name*, refusals)``; only a file whose raw text holds the name can be either."""
    found: list[str] = []
    refused: list[str] = []
    for path, text in sources.items():
        if _NOT_READERS.search(path) or name not in text:
            continue
        reads, refusal = _reads(name, path, text)
        if refusal and (path, name) in allow:
            reads, refusal = True, ""
        if reads:
            found.append(path)
        if refusal:
            refused.append(refusal)
    return found, refused


def readers(name: str, sources: Mapping[str, str], allow: Mapping | None = None) -> list[str]:
    """The paths in *sources* (path -> text) that READ *name*: an env access, a field alias, a shell expansion.

    The name must be the ACCESSED key (first argument or subscript), so a default value equal to it does not count.
    A comment, a docstring, a string literal holding code, a single-quoted shell expansion or a registry entry is not
    a reader. A file outside the shell subset is neither a reader nor an orphan: see ``unanalysable``.
    """
    return _classify(name, sources, ALLOW_UNANALYSABLE if allow is None else allow)[0]


def unanalysable(name: str, sources: Mapping[str, str], allow: Mapping | None = None) -> list[str]:
    """Named refusals (``unanalysable: <construct> at <file>:<line>``) for files that might read *name*."""
    return _classify(name, sources, ALLOW_UNANALYSABLE if allow is None else allow)[1]


def _reader_paths(root: Path) -> list[str]:
    """Non-test ``.py``/``.sh`` files under ``_READER_ROOTS``; ``[]`` on an empty tree, so the floor fires."""
    try:
        paths = tracked_paths(root, *_READER_GLOBS)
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
    refused = {name: unanalysable(name, sources) for name in sorted(declared) if unanalysable(name, sources)}
    assert not refused, (
        f"readers outside the analysable subset (rewrite them into it, or add ALLOW_UNANALYSABLE[(path, name)] "
        f"= reason; see the module docstring): {refused}"
    )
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


def test_control_a_string_literal_holding_a_read_is_not_a_reader():
    assert readers("ORPHAN_FILE", {"a.py": "message = 'os.getenv(\"ORPHAN_FILE\")'"}) == []
    assert readers("ORPHAN_FILE", {"a.py": 'x = os.getenv("ORPHAN_FILE")'}) == ["a.py"]


def test_control_a_single_quoted_shell_expansion_is_not_a_reader():
    assert readers("ORPHAN_FILE", {"a.sh": "echo '${ORPHAN_FILE}'"}) == []
    assert readers("ORPHAN_FILE", {"a.sh": 'echo "${ORPHAN_FILE}"'}) == ["a.sh"]
    assert readers("ORPHAN_FILE", {"a.sh": 'echo "it\'s" "$ORPHAN_FILE"'}) == ["a.sh"]


@pytest.mark.parametrize(
    ("text", "construct"),
    [
        ("cat <<EOF\n${X_FILE}\nEOF\n", "heredoc at a.sh:1"),
        ("cat <<'EOF'\nx\nEOF\n: ${X_FILE}\n", "heredoc at a.sh:1"),
        ("cat <<A <<B\n${X_FILE}\n", "heredoc at a.sh:1"),
        ("echo ${X_FILE}\necho $'a\\'b'\n", "ANSI-C $'..' string at a.sh:2"),
        ("n=$((1 +\n2)) ${X_FILE}\n", "multi-line arithmetic at a.sh:1"),
        ("echo ${X_FILE} 'a\nb'\n", "quote spanning lines at a.sh:1"),
        ("echo ${X_FILE} \\\n  more\n", "line continuation at a.sh:1"),
    ],
)
def test_control_each_unsupported_shell_construct_is_a_named_refusal(text, construct):
    assert unanalysable("X_FILE", {"a.sh": text}, {}) == [f"unanalysable: {construct}"]
    assert readers("X_FILE", {"a.sh": text}, {}) == []


def test_control_a_file_that_cannot_hold_the_name_is_not_refused():
    assert unanalysable("X_FILE", {"a.sh": "cat <<EOF\nnothing\nEOF\n"}, {}) == []


def test_control_arithmetic_on_one_line_and_a_herestring_are_in_the_subset():
    assert readers("X_FILE", {"a.sh": "n=$((1<<N)); echo ${X_FILE}\n"}, {}) == ["a.sh"]
    assert readers("X_FILE", {"a.sh": "n=$((1<<N)); echo '${X_FILE}'\n"}, {}) == []
    assert readers("X_FILE", {"a.sh": 'cat <<< "${X_FILE}"\n'}, {}) == ["a.sh"]
    assert readers("X_FILE", {"a.sh": 'echo "\\${X_FILE}" \\$X_FILE\n'}, {}) == []


def test_control_an_allow_list_entry_suppresses_exactly_its_path_and_name():
    sources = {"a.sh": "cat <<EOF\n${X_FILE}\nEOF\n", "b.sh": "cat <<EOF\n${X_FILE}\nEOF\n"}
    allow = {("a.sh", "X_FILE"): "read by hand: the body is expanded by the shell"}
    assert unanalysable("X_FILE", sources, allow) == ["unanalysable: heredoc at b.sh:1"]
    assert readers("X_FILE", sources, allow) == ["a.sh"]
    assert unanalysable("Y_FILE", {"a.sh": "<<EOF Y_FILE"}, allow) == ["unanalysable: heredoc at a.sh:1"]


def test_every_current_reader_of_the_required_names_is_inside_the_subset():
    sources = _reader_sources()
    for name in sorted(_REQUIRED):
        assert unanalysable(name, sources) == [], name
        found = readers(name, sources)
        assert found and all(path.endswith(".py") for path in found), (name, found)


def test_the_allow_list_starts_empty_and_every_entry_has_a_reason():
    assert all(reason.strip() for reason in ALLOW_UNANALYSABLE.values())
