# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Backend modules nothing in production imports or launches (#20512).

The population form of ``pipeline-scripts/check-new-module-callers.sh``: the same question
("does this module have a production caller?"), the same production filter (no test, fixture or
conftest file counts as a caller), but asked of the whole tree and compared with a frozen
baseline instead of asked of one PR's ``git diff --diff-filter=A``. A new module with no caller
is simply a module that is not in the baseline. The script's matcher is a bare substring grep
(``from.*STEM|import.*STEM``), so the stem ``utils`` is "called" by anything; this one resolves
the dotted name, relative imports included.

WHAT A CALLER IS
----------------
* another production ``.py`` file that imports the module (``import a.b``, ``from a import b``,
  ``from a.b import x``, relative forms resolved against the importer's package; in a script directory
  -- one whose name is not an identifier, such as ``auto-tools`` -- a bare ``import b`` or ``from b import x``
  names the sibling ``b.py``, because ``python script.py`` puts that directory on ``sys.path``) or names it as a
  dotted string (``importlib.import_module("a.b")``, the router registry's string entries);
* a production non-Python file (shell, YAML, systemd unit, Jinja, TOML, Dockerfile, Makefile)
  that names the dotted module (``python -m a.b``, ``uvicorn a.b:app``, a celery ``include``) or
  its path (``autobot-backend/a/b.py``, ``a/b.py``);
* a package's own ``plugin.json`` ``provides`` (#23842, #23844) that names a member of the module
  (``"target": "a.b:attr"``),
  when the module lies inside that package and production Python names the point. A declaration of a point nobody
  asks for, or of another package's module, connects nothing: the loader refuses the second as well;
* an Ansible ``files/`` folder, whose modules are copied to a node and imported there by their bare name. A task
  file in the ``tasks/`` beside it names the module, and an importer sits next to it. Either of two importers counts:
  in a role, a ``.py.j2`` template of the same role (#13766); in any such folder, a script of that ``files/`` that the
  same task file names too (#24151). The script needs a ``__main__`` guard, so two modules that nothing runs do not
  connect each other. A task or an importer alone connects nothing.

WHAT IS NOT CANDIDATE
---------------------
``__init__.py`` (a package is live when anything under it is); any module with an
``if __name__ == "__main__"`` guard (a launchable entry point; whether anything launches it is
not decidable from here); anything under a ``migrations/`` directory (a runner loads those by
scanning the directory, and ``orphaned_database_migrations_test`` owns that wiring); and
``testkit/`` (test support, which only tests import).

WHAT THIS CANNOT SEE
--------------------
* **Cyclic death**: ``A`` and ``B`` importing only each other, imported by nobody else, stay connected: the
  set grows from modules with no caller, so a cycle never enters it. (A chain ``A`` <- ``B`` <- nobody is
  reported whole, #23090.)
* **Name collisions**: backend and SLM modules share dotted names (``api.foo``); an import of
  either marks both connected, the safe direction for a guard that must not false-fail.
* **Loading by directory scan** (``pkgutil.iter_modules``, glob-and-import, plugin directories):
  a module loaded that way has no textual reference and is reported. It belongs in the baseline
  with its issue, or gains a reference.
* An import inside a docstring or a comment counts as a caller.
* Whether a connected module is *used*: an imported name nobody calls is invisible.
"""

from __future__ import annotations

import json
import re

from repo_tests._unconnected_common import Tree

from autobot_shared.plugin_sdk.connection_points import DECLARATION_FILE
from tools.lint._main_guard import source_has_main_guard

#: Trees whose modules are candidates. The first two are not packages (dashed names), so their
#: dotted names are relative to the directory; ``autobot_shared`` is a package and keeps its name.
BACKEND_ROOTS = ("autobot-backend", "autobot-slm-backend", "autobot_shared")
_NON_PACKAGE_ROOTS = ("autobot-backend", "autobot-slm-backend")

#: Non-Python production files that launch or configure Python modules.
_LAUNCHER_SUFFIXES = (
    ".sh",
    ".yml",
    ".yaml",
    ".service",
    ".j2",
    ".conf",
    ".toml",
    ".ini",
    ".cfg",
    "Dockerfile",
    "Makefile",
)

_FROM_RE = re.compile(r"from[ \t]+(\.*)([\w.]*)[ \t]+import[ \t]+(.*)", re.DOTALL)
_DOTTED_STR_RE = re.compile(r"""["']([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)["']""")
_QUOTED_RE = re.compile(r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""")
_TOKEN_RE = re.compile(r"[\w./\-]+")
#: A module in a ``files/`` folder; ``role`` is set when the folder that holds ``files/`` is a role.
_DEPLOYED_FILE_RE = re.compile(r"(?P<base>(?P<role>.+/roles/[^/]+)|.+)/files/(?P<stem>\w+)\.py")


def candidate_import_name(rel: str) -> str:
    """Dotted import name of a candidate file (relative to its import root)."""
    parts = rel.split("/")
    if parts[0] in _NON_PACKAGE_ROOTS:
        parts = parts[1:]
    parts[-1] = parts[-1].removesuffix(".py")
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _package_parts(rel: str) -> list[str]:
    parts = rel.split("/")[:-1]
    return parts[1:] if parts and parts[0] in _NON_PACKAGE_ROOTS else parts


def _without_texts(line: str) -> str:
    """*line* without its comment and with every quoted text empty: a ``#``, ``;`` or ``,`` in a text ends nothing."""
    return _QUOTED_RE.sub("''", line).split("#", 1)[0].strip()


def _statements(text: str):
    """The statements of every line of *text* that begins with an import, one string each.

    What follows on the line counts too (``import os; x = "#"; import a.b``, #21146). A parenthesised list is
    joined across its lines, and what follows its bracket is read as well. A trailing comment on any line of the
    list (``from a import (  # noqa``) is cut before joining, so it never swallows the names after it.

    Limit: a line is read by itself, so a triple-quoted text that begins on such a line is not seen as one, and a
    ``; import a.b`` inside it counts as an import.
    """
    lines = iter(text.split("\n"))
    for line in lines:
        stripped = line.lstrip()
        if not stripped.startswith(("from ", "import ")):
            continue
        joined = _without_texts(stripped)
        while "(" in (last := joined.rpartition(";")[2]) and ")" not in last:
            joined += " " + _without_texts(next(lines, ")"))
        yield from (statement.strip() for statement in joined.split(";"))


def _is_script_dir(rel: str) -> bool:
    """True when *rel* sits in a dashed directory, which cannot be a package: its scripts import siblings bare."""
    parent = rel.split("/")[-2] if rel.count("/") else ""
    return bool(parent) and not parent.isidentifier()


def _with_sibling_names(rel: str, refs: set[str]) -> set[str]:
    """*refs* plus each as a sibling of *rel*: ``import b`` in ``d/a.py`` also names ``d.b`` (script dirs only)."""
    prefix = ".".join(_package_parts(rel))
    if not prefix or not _is_script_dir(rel):
        return refs
    return refs | {f"{prefix}.{ref}" for ref in refs}


def import_refs(rel: str, text: str) -> set[str]:
    """Every dotted module name *text* (the source of *rel*) imports or names."""
    return _with_sibling_names(rel, _direct_refs(rel, text))


def _direct_refs(rel: str, text: str) -> set[str]:
    refs: set[str] = set()
    pkg = _package_parts(rel)
    for stmt in _statements(text):
        if stmt.startswith("import "):
            for item in stmt[len("import ") :].split(","):
                word = item.strip().split(" ")[0]
                if re.fullmatch(r"[\w.]+", word):
                    refs.add(word)
            continue
        found = _FROM_RE.match(stmt)
        if not found:
            continue
        dots, mod, names = found.groups()
        if dots:
            target = ".".join([*pkg[: max(len(pkg) - (len(dots) - 1), 0)], *([mod] if mod else [])])
        else:
            target = mod
        refs.add(target)
        for item in names.strip("() \t").split(","):
            word = item.strip().split(" ")[0].strip()
            if word.isidentifier():
                refs.add(f"{target}.{word}" if target else word)
    for dotted in _DOTTED_STR_RE.findall(text):
        parts = dotted.split(".")
        refs.update(".".join(parts[:i]) for i in range(1, len(parts) + 1))
    return refs


def candidates(tree: Tree) -> list[str]:
    """Production backend modules that could have a caller: not ``__init__``, not a ``__main__`` script."""
    return [
        rel
        for rel in tree.select(".py", under=BACKEND_ROOTS)
        if not rel.endswith("/__init__.py") and "/migrations/" not in rel and not source_has_main_guard(tree.text(rel))
    ]


def _path_suffixes(tree: Tree) -> set[str]:
    """Every trailing path of every ``.py`` token a launcher file mentions (``a/b/c.py`` -> ``b/c.py``, ``c.py``)."""
    out: set[str] = set()
    for rel in tree.select(*_LAUNCHER_SUFFIXES):
        for token in _TOKEN_RE.findall(tree.text(rel)):
            if token.endswith(".py"):
                pieces = token.split("/")
                out.update("/".join(pieces[i:]) for i in range(len(pieces)))
    return out


def _launcher_tokens(tree: Tree) -> set[str]:
    out: set[str] = set()
    for rel in tree.select(*_LAUNCHER_SUFFIXES):
        out.update(t for t in _TOKEN_RE.findall(tree.text(rel)) if "." in t)
    return out


def _importers(tree: Tree, wanted: dict[str, str]) -> dict[str, set[str]]:
    """Candidate dotted name -> the production files (other than itself) that import it."""
    found: dict[str, set[str]] = {name: set() for name in wanted}
    for rel in tree.select(".py"):
        for ref in import_refs(rel, tree.text(rel)):
            if ref in wanted and wanted[ref] != rel:
                found[ref].add(rel)
    return found


def _launched(tree: Tree, wanted: dict[str, str]) -> set[str]:
    """Candidate names a launcher file (workflow, script, unit) starts by name or path."""
    suffixes, tokens = _path_suffixes(tree), _launcher_tokens(tree)
    out = set()
    for name, rel in wanted.items():
        in_root = rel.split("/", 1)[1] if rel.split("/")[0] in _NON_PACKAGE_ROOTS else rel
        # `in_root` is `x.py` for a module at the top of its import root, so a bare `python x.py` names it.
        if name in tokens or rel in suffixes or in_root in suffixes:
            out.add(name)
    return out


def _asked_for(tree: Tree, point: str) -> bool:
    """Whether production Python names the connection point *point* as a string."""
    return any(f'"{point}"' in tree.text(rel) for rel in tree.select(".py"))


def _provided(tree: Tree, wanted: dict[str, str]) -> set[str]:
    """Candidate names their own package's ``plugin.json`` ``provides`` for a point the code asks for (#23842)."""
    out = set()
    for rel in tree.select(f"/{DECLARATION_FILE}", under=BACKEND_ROOTS):
        package = ".".join(_package_parts(rel))
        try:
            entries = dict(dict(json.loads(tree.text(rel))).get("provides") or {})
        except (ValueError, TypeError):
            continue  # the loader refuses an unreadable file too, so it connects nothing
        for point, entry in entries.items():
            target = entry.get("target") if isinstance(entry, dict) else None
            name = str(target).partition(":")[0]
            if name in wanted and name.startswith(f"{package}.") and _asked_for(tree, point):
                out.add(name)
    return out


def _imports(tree: Tree, paths, stem: str) -> bool:
    """Whether any file of *paths* imports the bare name *stem*."""
    return any(stem in import_refs(path, tree.text(path)) for path in paths)


def _scripts_sent(tree: Tree, base: str, sent: set[str]) -> list[str]:
    """The ``__main__`` scripts of ``base/files`` whose file names are among the tokens *sent* of a task file."""
    return [
        path
        for path in tree.select(".py", under=(f"{base}/files",))
        if path.rsplit("/", 1)[1] in sent and source_has_main_guard(tree.text(path))
    ]


def _deployed_beside_importer(tree: Tree, wanted: dict[str, str]) -> set[str]:
    """Candidate names in a ``files/`` folder that a task file names and that an importer beside them imports."""
    out = set()
    for name, rel in wanted.items():
        if not (found := _DEPLOYED_FILE_RE.fullmatch(rel)):
            continue
        base, role, stem = found.group("base", "role", "stem")
        tasks = (set(_TOKEN_RE.findall(tree.text(t))) for t in tree.select(".yml", under=(f"{base}/tasks",)))
        naming = [sent for sent in tasks if f"{stem}.py" in sent]
        if not naming:
            continue
        templates = tree.select(".py.j2", under=(f"{role}/templates",)) if role else []
        if _imports(tree, templates, stem) or any(
            _imports(tree, _scripts_sent(tree, base, sent), stem) for sent in naming
        ):
            out.add(name)
    return out


def unconnected(tree: Tree, cands: list[str] | None = None) -> list[str]:
    """Candidates no live production file reaches, sorted.

    A module imported only by unconnected modules is itself unconnected (#23090): the set grows to a fixed point.
    Only a candidate already in the set stops counting as a caller; anything else (an ``__init__``, a ``__main__``
    script, a migration, a test-free non-candidate) stays a live root.
    """
    cands = candidates(tree) if cands is None else cands
    wanted = {candidate_import_name(rel): rel for rel in cands}
    importers = _importers(tree, wanted)
    launched = _launched(tree, wanted) | _provided(tree, wanted) | _deployed_beside_importer(tree, wanted)
    dead = {name for name in wanted if name not in launched and not importers[name]}
    while True:
        dead_rels = {wanted[name] for name in dead}
        grown = {name for name in wanted if name not in launched and name not in dead and importers[name] <= dead_rels}
        if not grown:
            return sorted(wanted[name] for name in dead)
        dead |= grown
