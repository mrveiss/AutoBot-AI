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


_ARITH = re.compile(r"\(\([^\n]*?\)\)")
_HEREDOC_OPEN = re.compile(r"(?<!<)<<(?!<)(-?)[ \t]*")
_HEREDOC_WORD = re.compile(r"(\\?)(['\"]?)([A-Za-z_]\w*)\2")


class _Line:
    """One shell line scanned for quoting.

    ``kept`` drops literal spans (``'...'``, ``$'...'``); ``mask`` is the line with the CONTENT of every quoted span
    replaced by NUL, same length, so a ``<<`` inside a string cannot be mistaken for syntax; ``quote`` is what is still
    open at the end of the line (``""``, ``'``, ``"`` or ``$'``).
    """

    def __init__(self, text: str, quote: str) -> None:
        self.text, self.quote = text, quote
        self.kept: list[str] = []
        self.mask = list(text)
        self.start = -1 if quote else 0
        self.i = 0
        while self.i < len(text):
            self._step()
            self.i += 1
        if self.quote:
            self._blank(len(text))

    def _blank(self, end: int) -> None:
        for k in range(self.start + 1, end):
            self.mask[k] = "\0"

    def _open(self, quote: str, at: int) -> None:
        self.quote, self.start = quote, at

    def _close(self, at: int) -> None:
        self._blank(at)
        self.quote = ""

    def _step(self) -> None:
        text, i, quote = self.text, self.i, self.quote
        ch = text[i]
        if quote in ("'", "$'"):
            if quote == "$'" and ch == "\\":  # ANSI-C string: a backslash escapes the next character
                self.i += 1
            elif ch == "'":
                self._close(i)
        elif ch == "\\":
            self.kept.append(text[i : i + 2])
            self.i += 1
        elif text[i : i + 2] == "$'" and not quote:
            self._open("$'", i + 1)
            self.i += 1
        elif ch == "'" and not quote:
            self._open("'", i)
        else:
            if ch == '"' and quote:
                self._close(i)
            elif ch == '"':
                self._open('"', i)
            self.kept.append(ch)


def _mask_arith(mask: str, carried: bool) -> tuple[str, bool]:
    """*mask* with arithmetic ``((...))`` spans blanked, and whether one is still open at the end of the line.

    An unclosed ``((`` carries to the line holding its ``))``, so a multi-line shift hides its ``<<`` too.
    """
    if carried:
        end = mask.find("))")
        if end < 0:
            return "\0" * len(mask), True
        mask = "\0" * (end + 2) + mask[end + 2 :]
    mask = _ARITH.sub(lambda m: "\0" * len(m[0]), mask)
    start = mask.find("((")
    if start < 0:
        return mask, False
    return mask[:start] + "\0" * (len(mask) - start), True


def _heredocs(text: str, mask: str) -> list[tuple[str, bool, bool]]:
    """``(delimiter, tabs stripped, body literal)`` for each heredoc the line opens, in order (``cat <<A <<B``).

    Found on the mask, so a ``<<`` inside a string or an arithmetic shift opens nothing; a quoted or backslashed
    delimiter makes the body literal.
    """
    found = []
    for opened in _HEREDOC_OPEN.finditer(mask):
        word = _HEREDOC_WORD.match(text, opened.end())
        if word:
            found.append((word[3], bool(opened[1]), bool(word[1] or word[2])))
    return found


def _in_heredoc(line: str, pending: list[tuple[str, bool, bool]], out: list[str]) -> None:
    """Consume one body line of the first pending heredoc: kept when expanded, dropped when literal."""
    delim, dash, literal = pending[0]
    if (line.lstrip("\t") if dash else line) == delim:
        pending.pop(0)
    elif not literal:
        out.append(line)


def _without_single_quoted(text: str) -> str:
    """*text* with every shell literal span blanked: ``'${X}'``, ``$'${X}'`` and a quoted heredoc body expand nothing.

    An unquoted heredoc body IS expanded, so it is kept and an apostrophe in it opens no quote span.
    """
    out: list[str] = []
    quote = ""
    arith = False
    pending: list[tuple[str, bool, bool]] = []
    for line in text.split("\n"):
        if pending:
            _in_heredoc(line, pending, out)
            continue
        scan = _Line(line, quote)
        quote = scan.quote
        out.append("".join(scan.kept))
        mask, arith = _mask_arith("".join(scan.mask), arith)
        if not quote:
            pending = _heredocs(line, mask)
    return "\n".join(out)


def _shell_reads(name: str, text: str) -> bool:
    """Whether shell *text* expands ``$name`` / ``${name...}`` outside a comment and outside single quotes."""
    code = "\n".join(line.text for line in code_lines(text, name="x.sh", strip_trailing=True))
    return re.search(rf"\$\{{?{re.escape(name)}\b", _without_single_quoted(code)) is not None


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


def _reads(name: str, path: str, text: str) -> bool:
    if path.endswith(".py"):
        try:
            return _python_reads(name, text)
        except SyntaxError:
            return False
    return _shell_reads(name, text)


def readers(name: str, sources: Mapping[str, str]) -> list[str]:
    """The paths in *sources* (path -> text) that READ *name*: an env access, a field alias, a shell expansion.

    The name must be the ACCESSED key (first argument or subscript), so a default value equal to it does not count.
    A comment, a docstring, a string literal holding code, a single-quoted shell expansion or a registry entry is not
    a reader: Python is read through ``ast``, shell with comments and single-quoted spans removed.
    """
    return [path for path, text in sources.items() if not _NOT_READERS.search(path) and _reads(name, path, text)]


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


def test_control_heredoc_bodies_and_ansi_c_strings_in_shell():
    assert readers("X_FILE", {"a.sh": 'cat <<EOF\ndon\'t\nEOF\ncat "${X_FILE}"\n'}) == ["a.sh"]
    assert readers("X_FILE", {"a.sh": "cat <<EOF\ndon't ${X_FILE}\nEOF\n"}) == ["a.sh"]
    assert readers("X_FILE", {"a.sh": "cat <<-EOF\n\tdon't\n\tEOF\n: ${X_FILE}\n"}) == ["a.sh"]
    assert readers("X_FILE", {"a.sh": "cat <<'EOF'\n${X_FILE}\nEOF\n"}) == []
    assert readers("X_FILE", {"a.sh": 'cat <<"EOF"\n${X_FILE}\nEOF\n'}) == []
    assert readers("X_FILE", {"a.sh": "echo $'it\\'s'; echo ${X_FILE}\n"}) == ["a.sh"]
    assert readers("X_FILE", {"a.sh": "echo $'${X_FILE}'\n"}) == []


def test_control_heredoc_edges_in_shell():
    assert readers("X_FILE", {"a.sh": "cat <<'EOF'\nx\nEOF\ncat \"$X_FILE\"\n"}) == ["a.sh"]
    assert readers("X_FILE", {"a.sh": "cat <<EOF\nbody ${X_FILE}\n"}) == ["a.sh"]
    assert readers("X_FILE", {"a.sh": "cat <<EOF | x\n${X_FILE}\nEOF\n"}) == ["a.sh"]
    assert readers("X_FILE", {"a.sh": 'cat <<< "${X_FILE}"\n'}) == ["a.sh"]
    assert readers("X_FILE", {"a.sh": "echo '<<\"EOF\"'\necho ${X_FILE}\n"}) == ["a.sh"]
    assert readers("X_FILE", {"a.sh": "n=$((1<<N)); echo '${X_FILE}'\n"}) == []
    assert readers("X_FILE", {"a.sh": "n=$((1<<N))\necho ${X_FILE}\n"}) == ["a.sh"]
    assert readers("X_FILE", {"a.sh": "cat <<\\EOF\n${X_FILE}\nEOF\n"}) == []


def test_control_arithmetic_and_multiline_quotes_in_shell():
    assert readers("X_FILE", {"a.sh": "(( i<<2 ))\necho ${X_FILE}\n"}) == ["a.sh"]
    assert readers("X_FILE", {"a.sh": "echo 'a <<EOF\nb' ${X_FILE}\n"}) == ["a.sh"]
    assert readers("X_FILE", {"a.sh": "echo 'a <<EOF\n${X_FILE}'\n"}) == []


def test_control_two_heredocs_on_one_line_and_a_multiline_shift():
    assert readers("X_FILE", {"a.sh": "cat <<'A' <<B\n${X_FILE}\nA\nb\nB\n"}) == []
    assert readers("X_FILE", {"a.sh": "cat <<A <<'B'\n${X_FILE}\nA\n${X_FILE}\nB\n"}) == ["a.sh"]
    assert readers("X_FILE", {"a.sh": "cat <<A <<'B'\nA\n${X_FILE}\nB\necho ${X_FILE}\n"}) == ["a.sh"]
    assert readers("X_FILE", {"a.sh": "n=$((1 <<\n2))\necho ${X_FILE}\n"}) == ["a.sh"]
    assert readers("X_FILE", {"a.sh": "n=$((1 <<\n2)) '${X_FILE}'\n"}) == []
