# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The knowledge-base populate script has ONE home (#19339, maintainer decision 2026-10-26).

``autobot-infrastructure/shared/scripts/populate_knowledge_base.py`` adds the project documentation
through the KB layer; ``--patterns`` covers the docs-only variant. Four copies were retired:
``populate_kb_fixed.py`` (the same flow plus an env var nothing reads), ``populate_kb_chromadb.py``
(raw writes into the KB's Chroma store, around the KB layer), ``direct_kb_populate.py`` and
``populate_docs_knowledge.py``. ``simple_populate.py`` (online, through the backend API) and
``sync_kb_docs.py`` (incremental sync) keep their own jobs but import the one documentation set.

A copy shows up as its documentation set: this guard fails when any non-test infrastructure module
other than the home spells out a pattern list holding ``docs/**/*.md``.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare
from repo_tests._tracked import tracked_paths_under

from tools.lint import _parse_cache as parse_cache

_ROOT = repo_root()
_HOME = "autobot_shared/kb_doc_set.py"
_SCRIPT = "autobot-infrastructure/shared/scripts/populate_knowledge_base.py"
_ENGINE = "autobot-backend/knowledge_sync_incremental.py"
_CLI = "autobot-infrastructure/shared/scripts/sync_kb_docs.py"
_ROOTS = ("autobot-infrastructure",)
_MARKER = "docs/**/*.md"
#: A documentation glob however it is spelled: "docs/**/*.md", "docs/*.md", "docs/guides/**/*.md" ...
_DOC_GLOB = re.compile(r"^docs/.*\*.*\.md$")
_GLOB_CALLS = frozenset({"glob", "rglob", "iglob"})
#: Known copies left for their own issue (path -> the issue that retires them).
_KNOWN: dict[str, str] = {}


def _sources(root: Path) -> list[Path]:
    base = root / _ROOTS[0]
    if not base.is_dir():
        return []
    return [
        p
        for p in tracked_paths_under(base, "*.py")
        if not p.name.endswith("_test.py") and not p.name.startswith("test_")
    ]


REACH = declare(
    "kb-populate-doc-patterns",
    discover=_sources,
    growth=19,  # ~10%: ordinary growth between repins must not turn an unrelated PR red
    what="non-test infrastructure Python modules",
    roots=_ROOTS,
)


def _is_md_glob_call(node: ast.AST) -> bool:
    """``docs_dir.rglob("*.md")``: a documentation set built by hand. The receiver must name a docs
    directory -- an agents/ or prompts/ directory of .md files is a different concept."""
    if not (isinstance(node, ast.Call) and node.args and isinstance(node.func, ast.Attribute)):
        return False
    first = node.args[0]
    receiver = ast.unparse(node.func.value).lower()
    return (
        node.func.attr in _GLOB_CALLS
        and isinstance(first, ast.Constant)
        and str(first.value).endswith(".md")
        and "doc" in receiver
    )


def pattern_lists(source: str, rel: str) -> list[str]:
    """Each documentation glob in *source*: a ``docs/...*.md`` string, or a glob call over ``*.md``."""
    if rel == _HOME or rel in _KNOWN:
        return []
    try:
        tree = parse_cache.parse(source)
    except SyntaxError:
        return []
    return [
        f"{rel}:{node.lineno}"
        for node in ast.walk(tree)
        if (isinstance(node, ast.Constant) and isinstance(node.value, str) and _DOC_GLOB.match(node.value))
        or _is_md_glob_call(node)
    ]


def test_no_module_restates_the_documentation_set() -> None:
    files = REACH.examined(_ROOT)
    found = [h for p in files for h in pattern_lists(p.read_text(encoding="utf-8"), p.relative_to(_ROOT).as_posix())]
    REACH.completed(files)
    assert not found, f"import DOC_PATTERNS from {_HOME} (#19339): {found}"


def test_the_sync_cli_never_deletes_facts_itself() -> None:
    """The retired full sync bulk-deleted before collecting anything, and ran as a fallback (#19701)."""
    tree = parse_cache.parse((_ROOT / _CLI).read_text(encoding="utf-8"))
    calls = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert "delete_fact" not in calls


def test_the_sync_engine_reads_the_one_documentation_set() -> None:
    source = (_ROOT / _ENGINE).read_text(encoding="utf-8")
    assert "self.doc_patterns = list(DOC_PATTERNS)" in source
    assert not pattern_lists(source, _ENGINE)


@pytest.mark.parametrize(
    "source",
    [
        'doc_patterns = ["README.md", "CLAUDE.md", "docs/**/*.md"]\n',
        'for p in ("docs/**/*.md",):\n    pass\n',
        'PATTERN = "docs/*.md"\n',
        'files = self.docs_dir.rglob("*.md")\n',
        'files = Path(docs_root).glob("**/*.md")\n',
    ],
)
def test_a_restated_documentation_set_is_flagged(source: str) -> None:
    assert pattern_lists(source, "x.py")


def test_an_agents_dir_of_md_files_is_a_different_concept() -> None:
    assert not pattern_lists('files = agents_dir.glob("*.md")\n', "x.py")


def test_the_home_and_an_import_are_not_flagged() -> None:
    assert not pattern_lists('DOC_PATTERNS = ["docs/**/*.md"]\n', _HOME)
    assert not pattern_lists("from populate_knowledge_base import DOC_PATTERNS\n", "x.py")


def test_a_checkout_under_a_hidden_directory_still_collects_its_docs(tmp_path: Path) -> None:
    """The hidden-segment exclusion applies inside the checkout, not to the directories above it."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("populate_kb_hidden", _ROOT / _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    checkout = tmp_path / ".worktrees" / "t1"
    (checkout / "docs").mkdir(parents=True)
    (checkout / "docs" / "guide.md").write_text("# guide\n", encoding="utf-8")
    (checkout / "docs" / ".hidden.md").write_text("# hidden\n", encoding="utf-8")

    names = sorted(Path(fp).name for fp in module.collect_documentation_files(checkout))

    assert names == ["guide.md"]
