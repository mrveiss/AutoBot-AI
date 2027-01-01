# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The symbol-fork ratchet over three more name spaces (#23421).

Package names across import trees, module-level constants, and frontend component, composable and
store basenames. Each has its own section in ``symbol_fork_baseline.json``: a new collision fails,
an entry that no longer collides fails, and no section may gain an entry against the base commit.
The collectors and the boundary are in ``tools/lint/_name_spaces.py``.
"""

from __future__ import annotations

import functools
import json
import sys
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import base_text
from repo_tests.duplicate_names_ratchet_14908_test import is_thin_kit_reexport

from tools.lint import _parse_cache as parse_cache

_REPO_ROOT = repo_root()
sys.path.insert(0, str(_REPO_ROOT / "tools" / "lint"))

import _name_spaces as spaces  # noqa: E402
import check_symbol_forks as detector  # noqa: E402
from _scan_helpers import tracked_paths  # noqa: E402

_BASELINE_REL = "repo_tests/symbol_fork_baseline.json"
BASELINE = json.loads((_REPO_ROOT / _BASELINE_REL).read_text(encoding="utf-8"))
SECTIONS = ("packages", "constants", "frontend_names")

# Reach floors, on what was read and never on what was found. Measured: 10,879 tracked .py files and
# 1,273 frontend component, composable and store files.
_MIN_PYTHON_FILES = 9000
_MIN_FRONTEND_FILES = 1000


@functools.lru_cache(maxsize=None)
def _measured(section: str) -> dict[str, list[str]]:
    if section == "frontend_names":
        rels = tracked_paths(_REPO_ROOT, *spaces.BASENAME_ROOTS)
        counted = sum(map(spaces.is_frontend_named_file, rels))
        assert counted >= _MIN_FRONTEND_FILES, f"only {counted} frontend files read; the sweep collapsed"
        return spaces.basename_collisions(rels, _REPO_ROOT, is_thin_kit_reexport)
    rels = tracked_paths(_REPO_ROOT, "*.py")
    assert len(rels) >= _MIN_PYTHON_FILES, f"only {len(rels)} .py files listed; the sweep collapsed"
    if section == "packages":
        return spaces.package_collisions(rels)
    population = tracked_paths(_REPO_ROOT, *detector.ROOTS)
    found, parsed = spaces.constant_collisions(population, _REPO_ROOT, parse_cache.parse)
    assert parsed >= detector.MIN_FILES_PARSED, f"only {parsed} files parsed; the sweep collapsed"
    return found


def _problems(found: dict[str, list[str]], frozen: list[str]) -> list[str]:
    """New collisions and stale entries, one message each."""
    new = [
        f"NEW collision {name!r} in {found[name]}: give one of them its own name, or keep one definition"
        for name in sorted(set(found) - set(frozen))
    ]
    stale = [
        f"STALE entry {name!r}: the name no longer collides; delete it from {_BASELINE_REL}"
        for name in sorted(set(frozen) - set(found))
    ]
    return new + stale


@pytest.mark.parametrize("section", SECTIONS)
def test_the_section_matches_the_tree(section: str) -> None:
    problems = _problems(_measured(section), BASELINE[section])
    assert not problems, f"{section} (#23421):\n" + "\n".join(problems)


@pytest.mark.parametrize("section", SECTIONS)
def test_the_section_did_not_gain_an_entry_against_the_base(section: str) -> None:
    text = base_text(_REPO_ROOT, _BASELINE_REL)
    before = json.loads(text).get(section) if text else None
    if before is None:
        return  # the section is introduced by this change
    added = sorted(set(BASELINE[section]) - set(before))
    assert not added, f"{section} only shrinks (#23421); added against the base: {added}"


def test_the_baseline_states_the_boundary() -> None:
    assert BASELINE["_boundary"].endswith(spaces.NAME_SPACE_BOUNDARY)


def test_a_freeze_keeps_the_name_space_sections(tmp_path: Path, monkeypatch) -> None:
    copy = tmp_path / "baseline.json"
    copy.write_text(json.dumps(BASELINE), encoding="utf-8")
    monkeypatch.setattr(detector, "BASELINE", copy)
    monkeypatch.setattr(detector, "_REPO_ROOT", tmp_path)
    detector.write_baseline({"OnlyName"})
    written = json.loads(copy.read_text(encoding="utf-8"))
    assert written["clusters"] == ["OnlyName"]
    assert {key: written[key] for key in SECTIONS} == {key: BASELINE[key] for key in SECTIONS}
    assert written["_boundary"].endswith(spaces.NAME_SPACE_BOUNDARY)


def _write(root: Path, files: dict[str, str]) -> list[str]:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return sorted(files)


def test_a_planted_package_collision_fails() -> None:
    rels = ["autobot-backend/widgets/a.py", "autobot-slm-backend/widgets.py", "gadgets/b.py"]
    rels += ["autobot-npu-worker/gadgets/c.py", "autobot-backend/main.py", "autobot-slm-backend/main.py"]
    rels += ["autobot-backend/tests/d.py", "autobot-slm-backend/tests/e.py"]
    found = spaces.package_collisions(rels)
    assert sorted(found) == ["gadgets", "widgets"], "entry points and test dirs are outside the boundary"
    assert _problems(found, ["gadgets"])[0].startswith("NEW collision 'widgets'")


def test_a_planted_constant_collision_fails(tmp_path: Path) -> None:
    rels = _write(
        tmp_path,
        {
            "tools/a.py": 'LIMIT = 1\n_PRIVATE = 1\nlower = 1\nT = TypeVar("T")\nSHARED = 2\n',
            "tools/b.py": 'LIMIT: int = 2\n_PRIVATE = 2\nlower = 2\nT = TypeVar("T")\nSHARED = home.SHARED\n',
        },
    )
    found, parsed = spaces.constant_collisions(rels, tmp_path)
    assert parsed == 2
    assert sorted(found) == ["LIMIT"], "private, lower-case, type parameters and rebindings are not counted"
    assert _problems(found, [])[0].startswith("NEW collision 'LIMIT'")


def test_a_file_that_does_not_parse_fails_the_count(tmp_path: Path) -> None:
    rels = _write(tmp_path, {"tools/broken.py": "LIMIT = (\n"})
    with pytest.raises(ValueError, match="tools/broken.py does not parse"):
        spaces.constant_collisions(rels, tmp_path)


def test_a_planted_frontend_basename_collision_fails(tmp_path: Path) -> None:
    body = "export const a = 1\n"
    rels = _write(
        tmp_path,
        {
            "autobot-frontend/src/components/Card.vue": "",
            "libs/autobot-ui/src/components/Card.vue": "",
            "autobot-frontend/src/App.vue": "",
            "autobot-slm-frontend/src/App.vue": "",
            "autobot-frontend/src/composables/useThing.ts": body,
            "autobot-plugins/x/src/composables/useThing.ts": body,
            "autobot-frontend/src/stores/session.ts": body,
            "autobot-slm-frontend/src/stores/session.ts": "export { session } from '@autobot/ui'\n",
            "autobot-frontend/src/utils/format.ts": body,
            "autobot-slm-frontend/src/utils/format.ts": body,
        },
    )
    found = spaces.basename_collisions(rels, tmp_path, is_thin_kit_reexport)
    assert sorted(found) == ["Card.vue", "useThing.ts"], "entry points, kit re-exports and utils are not counted"
    assert _problems(found, ["Card.vue"])[0].startswith("NEW collision 'useThing.ts'")


def test_a_name_that_disappears_is_reported_as_stale() -> None:
    assert _problems({}, ["Gone.vue"]) == [
        f"STALE entry 'Gone.vue': the name no longer collides; delete it from {_BASELINE_REL}"
    ]
