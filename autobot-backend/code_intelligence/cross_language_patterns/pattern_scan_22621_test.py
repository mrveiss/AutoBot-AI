# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Cross-language file collection and extraction run in the code-analysis process (#22621)."""

import pickle

import pytest

from code_intelligence.cross_language_patterns import detector as detector_module
from code_intelligence.cross_language_patterns.pattern_scan import CrossLanguageScan


def _project(root):
    backend = root / "autobot-backend"
    frontend = root / "autobot-frontend" / "src"
    backend.mkdir(parents=True)
    frontend.mkdir(parents=True)
    (backend / "models.py").write_text("class User(BaseModel):\n    name: str\n", encoding="utf-8")
    (frontend / "types.ts").write_text("export interface User {\n  name: string\n}\n", encoding="utf-8")
    return root


def test_the_scan_result_crosses_the_process_boundary(tmp_path):
    result = CrossLanguageScan(str(_project(tmp_path)), pattern_cap=100).scan()

    assert (result.python_files, result.typescript_files, result.vue_files) == (1, 1, 0)
    assert [p["name"] for p in result.python_patterns] == ["User"]
    assert pickle.loads(pickle.dumps(result)) == result


def test_the_pattern_cap_stops_the_extraction(tmp_path):
    result = CrossLanguageScan(str(_project(tmp_path)), pattern_cap=0).scan()

    assert (result.python_patterns, result.typescript_patterns, result.vue_patterns) == ([], [], [])


@pytest.mark.asyncio
async def test_the_detector_sends_the_scan_to_the_isolated_process(tmp_path, monkeypatch):
    sent = []

    async def isolated(cls, init_kwargs, method_name):
        sent.append((cls, method_name))
        return getattr(cls(**init_kwargs), method_name)()

    monkeypatch.setattr(detector_module, "run_isolated", isolated)
    detector = detector_module.CrossLanguagePatternDetector(
        project_root=str(_project(tmp_path)), use_llm=False, use_cache=False
    )

    analysis = await detector.run_analysis()

    assert sent == [(CrossLanguageScan, "scan")]
    assert not analysis.errors
    assert (analysis.python_files_analyzed, analysis.typescript_files_analyzed) == (1, 1)
    assert analysis.total_patterns >= 2
