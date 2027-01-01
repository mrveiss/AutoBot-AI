# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Data store locations are declared once: autobot_data.db (#18060) and the ChromaDB folder (#18336).

`config.data_db` (`AUTOBOT_DATA_DB`) is the one place the shared SQLite store's
location is declared. `nl_database_service.py` and `conversation_file_manager.py`
already read it. `skills/db.py` reassembled the same path from `config.base_dir`
plus literal segments, so it could not be repointed with the others and a
deployment that moved the store would have left it reading a stale location.

A path reassembled from literals is a second declaration of one fact -- the same
shape as a package version restated in a second manifest. This guard keeps the
count at one.

The ChromaDB folder has one resolver, `autobot_shared/runtime_data_paths.py`; no other Python module builds
`data/chromadb` itself. Shell, YAML and ansible files are not read here.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from repo_tests._paths import repo_root
from repo_tests._reach import declare

from tools.lint import _parse_cache as parse_cache

_ROOTS = ("autobot-backend", "autobot-infrastructure", "autobot_shared")

#: The filename, for the cheap pre-filter only. The real decision is made by
#: `_path_literals`, because a regex cannot tell a path from prose that happens
#: to name the file -- `description="... use 'local' for autobot_data.db"` is
#: documentation, not a construction, and matching it would make the guard cry
#: wolf on a Pydantic field description.
_FILENAME = "autobot_data.db"


def _path_literals(text: str) -> list[str]:
    """String constants that are a PATH ending in the filename, parsed as code.

    A path literal has no whitespace: `"data/autobot_data.db"` is a path,
    `"Use 'local' for autobot_data.db instead"` is a sentence. Asking the AST
    for string constants and then testing their shape separates the two; a
    regex over raw characters cannot, because both are quoted text.
    """
    try:
        tree = parse_cache.parse(text)
    except SyntaxError:
        return []
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        value = node.value
        if value.endswith(_FILENAME) and not any(c.isspace() for c in value):
            found.append(f"line {node.lineno}: {value}")
    return found


def _discover(root: Path) -> list[Path]:
    """Production Python under ROOTS -- the population this guard must reach."""
    found: list[Path] = []
    for sub in _ROOTS:
        base = root / sub
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            parts = set(path.parts)
            if "tests" in parts or "node_modules" in parts or path.name.endswith("_test.py"):
                continue
            found.append(path)
    return found


def _all_python(root: Path) -> int:
    """Every `.py` under ROOTS, tests included -- the reference population."""
    total = 0
    for sub in _ROOTS:
        base = root / sub
        if base.is_dir():
            total += sum(1 for p in base.rglob("*.py") if "node_modules" not in p.parts)
    return total


#: Measured 2026-10-07: 2,776 production files of 4,754 total `.py` under ROOTS
#: -- 58.4%. Expressed as a fraction of that reference rather than an absolute
#: floor, because the reference exists and a fraction scales: an absolute number
#: goes stale the moment the tree grows, and the first version of this
#: declaration picked 2,000 "to leave room", which is 776 below the live
#: population -- precisely the weak floor `verify_floor` refuses, since it would
#: pass while most of the tree stopped being reached.
#:
#: 0.50 against a 0.584 reading: the band below is the share of production code
#: that could become test code before the sweep is meaningfully narrower.
#: 2027-01-01, with autobot-infrastructure added for the ChromaDB folder (#18336): 4,412 of 8,249, 53.5%.
PRODUCTION_PY = declare(
    "data-db-path-production-python",
    discover=_discover,
    reference=_all_python,
    min_fraction=0.50,
    roots=_ROOTS,
    what="production Python files scanned for a hand-built data store path (#18060, #18336)",
)


def _production_sources():
    for path in PRODUCTION_PY.discover(repo_root()):
        yield path, path.read_text(encoding="utf-8", errors="replace")


def _reads_the_ssot_key(text: str) -> bool:
    """Whether *text* contains an EXECUTABLE read of the key, parsed as code.

    A regex over raw text earns the exemption from a comment or a docstring:
    `# TODO: switch to config.data_db` would have exempted a module that never
    reads it. The exemption has to be a real attribute access or a real env
    lookup, so the question is asked of the AST, not of the characters.
    """
    try:
        tree = parse_cache.parse(text)
    except SyntaxError:
        return False  # unparseable: cannot establish a read, so do not exempt
    for node in ast.walk(tree):
        # config.data_db / settings.misc.data_db / anything.data_db.
        # `ast.Load` specifically: `config.data_db = x` is a WRITE, and a module
        # that assigns the key while still building its own path has not read it.
        if isinstance(node, ast.Attribute) and node.attr == "data_db" and isinstance(node.ctx, ast.Load):
            return True
        # os.getenv("AUTOBOT_DATA_DB") / os.environ["AUTOBOT_DATA_DB"]
        if isinstance(node, ast.Constant) and node.value == "AUTOBOT_DATA_DB":
            return True
    return False


def test_no_module_builds_the_data_db_path_without_reading_the_ssot_key():
    """A literal `autobot_data.db` is fine in prose or as a fallback beside the key."""
    offenders = []
    for path, text in _production_sources():
        if _FILENAME not in text:
            continue  # cheap pre-filter; the AST pass below decides
        literals = _path_literals(text)
        if not literals:
            continue  # named only in prose or a docstring
        if _reads_the_ssot_key(text):
            continue  # reads the key; a literal fallback beside it is allowed
        rel = path.relative_to(repo_root())
        offenders.extend(f"{rel}:{lit}" for lit in literals)
    assert not offenders, (
        "these modules name autobot_data.db without reading `config.data_db` --\n"
        "the store's location is declared once, in SSOT config:\n  " + "\n  ".join(offenders)
    )


def test_the_matcher_discriminates():
    """Contrast pair -- otherwise a broken regex passes as happily as a clean tree."""
    assert _path_literals('os.path.join(base, "data", "autobot_data.db")')
    assert _path_literals("p = Path(d) / 'autobot_data.db'")
    # A path prefix inside the quotes is the same construction.
    assert _path_literals('p = Path("data/autobot_data.db")')
    # Prose naming the file is documentation, not a construction.
    assert not _path_literals("f = Field(description=\"Use 'local' for autobot_data.db\")")
    assert not _path_literals("# the local autobot_data store")
    assert _reads_the_ssot_key("_LOCAL_DB_PATH = config.data_db")
    assert _reads_the_ssot_key('p = os.getenv("AUTOBOT_DATA_DB")')
    assert not _reads_the_ssot_key("base = config.base_dir")
    # Assigning the key is not reading it.
    assert not _reads_the_ssot_key("config.data_db = '/tmp/x.db'")
    # The exemption is not earned by naming the key in prose.
    assert not _reads_the_ssot_key("# TODO: switch to config.data_db one day")
    assert not _reads_the_ssot_key('"""Docstring mentioning AUTOBOT_DATA_DB."""')


_CHROMA_RESOLVER = "autobot_shared/runtime_data_paths.py"
#: Files allowed to spell it: held by another open branch (the entry goes when that lands), a test's sample, or a diagnostic.
_CHROMA_ALLOWED = {
    "autobot-backend/code_intelligence/cross_language_patterns/detector.py": "#24570",
    "autobot-backend/config/defaults.py": "#24564",
    "autobot-backend/services/config_service.py": "#24564",
    # #24364 removes this spelling: the entry goes when main with #24364 is merged into this branch.
    "autobot-backend/utils/async_chromadb_client.py": "#24364",
    "autobot-infrastructure/shared/scripts/analysis/analyze_chromadb_data.py": "reads the folder it is run in",
    "autobot-backend/services/knowledge/test_doc_indexer_populated_20886.py": "a test, named test_*",
}
_CHROMA_SPELLING = re.compile(r"(^|/)data/chromadb(/|$)")
_PATH_BUILDERS = {"join", "joinpath", "Path", "get_data_path"}


def _is_chromadb(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value == "chromadb"


def _chromadb_constructions(text: str) -> list[int]:
    """Lines that build the ChromaDB folder: the spelled path, `x / "chromadb"`, or a path call taking it."""
    try:
        tree = parse_cache.parse(text)
    except SyntaxError:
        return []
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            value = node.value
            built = bool(_CHROMA_SPELLING.search(value)) and not any(c.isspace() for c in value)
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            built = _is_chromadb(node.right)
        elif isinstance(node, ast.Call):
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            built = name in _PATH_BUILDERS and any(map(_is_chromadb, node.args))
        else:
            continue
        if built:
            found.append(node.lineno)
    return sorted(found)


def test_only_the_resolver_builds_the_chromadb_path():
    offenders = {}
    for path, text in _production_sources():
        if "chromadb" in text and (lines := _chromadb_constructions(text)):
            offenders[path.relative_to(repo_root()).as_posix()] = lines
    assert _CHROMA_RESOLVER in offenders, "the matcher no longer sees the resolver itself"
    assert set(offenders) - {_CHROMA_RESOLVER} == set(_CHROMA_ALLOWED), (
        "build the ChromaDB folder with autobot_shared.runtime_data_paths (chromadb_store_dir); "
        f"drop an allowed entry that no longer builds it. Found: {offenders}"
    )


def test_the_chromadb_matcher_discriminates():
    assert _chromadb_constructions('p = Path("data/chromadb")')
    assert _chromadb_constructions('p = root / "data" / "chromadb"')
    assert _chromadb_constructions('p = os.path.join(base, "data", "chromadb")')
    assert _chromadb_constructions('p = get_data_path("chromadb")')
    assert _chromadb_constructions('f = "data/chromadb/chroma.sqlite3"')
    assert not _chromadb_constructions("p = chromadb_store_dir()")
    assert not _chromadb_constructions('register_loader("chromadb")')
    assert not _chromadb_constructions('x = {"source": "chromadb"}')
    assert not _chromadb_constructions('log("could not open data/chromadb today")')
    assert not _chromadb_constructions('p = Path("data/chromadb_kb")')
