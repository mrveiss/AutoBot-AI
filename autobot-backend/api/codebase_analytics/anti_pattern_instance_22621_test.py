# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The scan's per-file anti-pattern pass uses one detector, no event loop, and no state across files (#22621)."""

import asyncio

import pytest

from api.codebase_analytics import analyzers, anti_pattern_instance
from code_analysis.src.anti_pattern_detector import AntiPatternDetector

_WIDE = "class Wide:\n    def many(self, a, b, c, d, e, f, g, h):\n        return a\n"
_SMALL = "class Small:\n    def one(self):\n        return 1\n"


@pytest.fixture
def constructions(monkeypatch):
    """The detectors constructed during the test, from a cold shared instance."""
    built = []
    init = AntiPatternDetector.__init__

    def counting(self, *args, **kwargs):
        built.append(self)
        init(self, *args, **kwargs)

    monkeypatch.setattr(AntiPatternDetector, "__init__", counting)
    monkeypatch.setattr(analyzers, "_analyzers_available", True)
    anti_pattern_instance._detector_of.cache_clear()
    yield built
    anti_pattern_instance._detector_of.cache_clear()


def _files(tmp_path, count):
    paths = []
    for index in range(count):
        path = tmp_path / f"m{index}.py"
        path.write_text(_WIDE if index % 2 == 0 else _SMALL, encoding="utf-8")
        paths.append(str(path))
    return paths


def _entities(result):
    return sorted(p["entity_name"] for p in result["anti_patterns"])


def test_a_scan_of_many_files_constructs_one_detector(constructions, tmp_path):
    found = [analyzers._run_anti_pattern_analysis(path) for path in _files(tmp_path, 6)]

    assert len(constructions) == 1
    assert found[0] and found[2] and found[4]


def test_the_per_file_path_creates_no_event_loop(constructions, tmp_path, monkeypatch):
    def refuse():
        raise AssertionError("a per-file pass created an event loop")

    monkeypatch.setattr(asyncio, "new_event_loop", refuse)

    result = anti_pattern_instance.codebase_anti_pattern_detector().analyze_file(_files(tmp_path, 1)[0])

    assert result["completed"] is True
    assert result["anti_patterns"]


def test_one_files_findings_do_not_reach_the_next(constructions, tmp_path):
    wide, small = _files(tmp_path, 2)
    shared = anti_pattern_instance.codebase_anti_pattern_detector()

    first = shared.analyze_file(wide)
    second = shared.analyze_file(small)

    assert any("Wide" in name for name in _entities(first))
    assert not any("Wide" in name for name in _entities(second))
    assert _entities(second) == _entities(AntiPatternDetector().analyze_file(small))
    assert (shared.modules, shared.classes, shared.all_defined_names) == ({}, {}, set())


@pytest.mark.asyncio
async def test_the_cross_file_pass_leaves_no_index_on_the_shared_detector(constructions, tmp_path):
    _files(tmp_path, 2)
    shared = anti_pattern_instance.codebase_anti_pattern_detector()

    await shared.analyze_cross_file_only(root_path=str(tmp_path), exclude_patterns=[])

    assert (shared.modules, shared.classes, shared.all_defined_names) == ({}, {}, set())
