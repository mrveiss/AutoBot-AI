# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The prompt API serves the prompt files the loader loads; no reader scans the unreferenced folder (#16121)."""

import ast
import asyncio
import os
from pathlib import Path

import pytest

from api.prompts import _collect_prompt_files
from autobot_shared.kb_doc_set import DOC_PATTERNS
from autobot_shared.prompt_files import is_prompt_file
from prompt_manager import PromptManager

_BACKEND = Path(__file__).parent
_PROMPTS = _BACKEND / "resources" / "prompts"
_UNREFERENCED = _BACKEND / "resources" / "prompts_unreferenced"


def _tree_files(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


async def _served(root: Path) -> set[str]:
    tasks = await _collect_prompt_files(str(root), "", asyncio.Semaphore(8))
    results = await asyncio.gather(*tasks)
    return {info["path"].replace(os.sep, "/") for info, _default in results if info}


def _loaded(root: Path) -> set[str]:
    manager = PromptManager.__new__(PromptManager)
    manager.prompts_dir = root
    return {rel.replace(os.sep, "/") for rel in manager._get_prompt_file_state()}


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("a.md", True),
        ("a.txt", True),
        ("a.prompt", True),
        ("a.yml", True),
        ("a.yaml", True),
        ("_context.md", False),
        (".hidden.md", False),
        ("settings", False),
        ("agent.py", False),
        ("a.md.bak", False),
    ],
)
def test_the_one_predicate_covers_the_extension_and_the_hidden_or_private_rule(name, expected):
    assert is_prompt_file(name) is expected


@pytest.mark.asyncio
async def test_the_served_set_equals_the_loaded_set_over_the_real_tree():
    served, loaded = await _served(_PROMPTS), _loaded(_PROMPTS)
    assert served, "the API served nothing from resources/prompts; the comparison would be vacuous"
    assert served == loaded, f"served-only {sorted(served - loaded)}, loaded-only {sorted(loaded - served)}"


def test_every_tree_file_the_readers_do_not_accept_is_hidden_or_private_metadata_or_a_baselined_module():
    """A file neither reader accepts must be a `_`/`.` name by the rule, or a `.py` module the unconnected-code
    baseline already tracks (#10603): moving it would rename a baseline key, which the baseline gate rejects."""
    baseline = (_BACKEND.parent / "repo_tests" / "unconnected_code_baseline.txt").read_text(encoding="utf-8")
    tracked = {
        line.split("\t")[0].removeprefix("module:") for line in baseline.splitlines() if line.startswith("module:")
    }
    unaccepted = {rel for rel in _tree_files(_PROMPTS) if not is_prompt_file(Path(rel).name)}
    for rel in unaccepted:
        repo_rel = (_PROMPTS / rel).relative_to(_BACKEND.parent).as_posix()
        assert Path(rel).name.startswith(("_", ".")) or repo_rel in tracked, rel


def test_both_readers_consult_the_one_predicate():
    for rel in ("api/prompts.py", "prompt_manager.py"):
        tree = ast.parse((_BACKEND / rel).read_text(encoding="utf-8"))
        imported = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module == "autobot_shared.prompt_files"
            for alias in node.names
        }
        assert "is_prompt_file" in imported, f"{rel} does not take its prompt-file rule from the shared module"
    manager = (_BACKEND / "prompt_manager.py").read_text(encoding="utf-8")
    assert 'startswith("_")' not in manager and 'startswith(".")' not in manager, "a second hidden-name rule is back"


def test_no_loaded_or_served_set_includes_the_unreferenced_folder():
    """The folder is a sibling of the readers' root, so neither reader's walk can reach it."""
    assert _UNREFERENCED.parent == _PROMPTS.parent and _UNREFERENCED != _PROMPTS
    assert not _UNREFERENCED.is_relative_to(_PROMPTS)
    assert all("prompts_unreferenced" not in rel for rel in _loaded(_PROMPTS))
    assert all("prompts_unreferenced" not in rel for rel in asyncio.run(_served(_PROMPTS)))
    assert _tree_files(_UNREFERENCED) == {"README.md", "settings", "context"}


def test_the_docs_sync_glob_does_not_reach_the_unreferenced_folder():
    repo = _BACKEND.parent
    assert any("resources/prompts" in p for p in DOC_PATTERNS), "the docs sync no longer names the prompt tree"
    reached = {m for pattern in DOC_PATTERNS for m in repo.glob(pattern)}
    assert reached, "the docs globs matched nothing; the comparison would be vacuous"
    assert not {p for p in _UNREFERENCED.rglob("*") if p.is_file()} & reached
