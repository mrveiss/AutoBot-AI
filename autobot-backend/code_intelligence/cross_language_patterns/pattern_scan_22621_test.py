# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Cross-language file collection and extraction run in the code-analysis process (#22621)."""

import pickle

import pytest

from code_intelligence.cross_language_patterns import detector as detector_module
from code_intelligence.cross_language_patterns.models import CrossLangPatternType
from code_intelligence.cross_language_patterns.pattern_scan import CrossLanguageScan

_ROUTES = """@router.post("/api/users")
async def create_user(payload):
    return payload


class Signup:
    @validator("email")
    def check_email(cls, value):
        return value
"""

_CALLS = """export function save(email: string) {
  validateEmail(email)
  return api.post("/api/users", { email })
}
"""


def _project(root):
    backend = root / "autobot-backend"
    frontend = root / "autobot-frontend" / "src"
    backend.mkdir(parents=True)
    frontend.mkdir(parents=True)
    (backend / "models.py").write_text("class User(BaseModel):\n    name: str\n", encoding="utf-8")
    (backend / "routes.py").write_text(_ROUTES, encoding="utf-8")
    (frontend / "types.ts").write_text("export interface User {\n  name: string\n}\n", encoding="utf-8")
    (frontend / "api.ts").write_text(_CALLS, encoding="utf-8")
    return root


def test_the_scan_result_crosses_the_process_boundary(tmp_path):
    result = CrossLanguageScan(str(_project(tmp_path)), pattern_cap=100).scan()

    assert (result.python_files, result.typescript_files, result.vue_files) == (2, 2, 0)
    python = {p["type"] for p in result.python_patterns}
    typescript = {p["type"] for p in result.typescript_patterns}
    assert {CrossLangPatternType.DTO_DEFINITION, CrossLangPatternType.API_ENDPOINT} <= python
    assert CrossLangPatternType.VALIDATION_RULE in python
    assert {CrossLangPatternType.API_CALL, CrossLangPatternType.VALIDATION_RULE} <= typescript
    assert pickle.loads(pickle.dumps(result)) == result


def test_the_pattern_cap_stops_the_extraction(tmp_path):
    result = CrossLanguageScan(str(_project(tmp_path)), pattern_cap=0).scan()

    assert (result.python_patterns, result.typescript_patterns, result.vue_patterns) == ([], [], [])


def test_a_scan_past_its_deadline_stops_and_says_so(tmp_path):
    result = CrossLanguageScan(str(_project(tmp_path)), pattern_cap=100).scan(deadline=0.0)

    assert result.timed_out is True
    assert (result.python_patterns, result.typescript_patterns, result.vue_patterns) == ([], [], [])


@pytest.mark.asyncio
async def test_the_detector_sends_the_scan_to_the_isolated_process(tmp_path, monkeypatch):
    sent = []

    async def isolated(cls, init_kwargs, method_name, *args):
        sent.append((cls, method_name))
        return getattr(cls(**init_kwargs), method_name)(*args)

    monkeypatch.setattr(detector_module, "run_isolated", isolated)
    detector = detector_module.CrossLanguagePatternDetector(
        project_root=str(_project(tmp_path)), use_llm=False, use_cache=False
    )

    analysis = await detector.run_analysis()

    assert sent == [(CrossLanguageScan, "scan")]
    assert not analysis.errors
    assert (analysis.python_files_analyzed, analysis.typescript_files_analyzed) == (2, 2)
    assert analysis.total_patterns >= 4


@pytest.mark.asyncio
async def test_a_scan_that_runs_out_of_time_is_an_error_not_a_partial_result(tmp_path, monkeypatch):
    async def isolated(cls, init_kwargs, method_name, *args):
        return getattr(cls(**init_kwargs), method_name)(*args)

    monkeypatch.setattr(detector_module, "run_isolated", isolated)
    detector = detector_module.CrossLanguagePatternDetector(
        project_root=str(_project(tmp_path)), use_llm=False, use_cache=False, scan_limit_s=0
    )

    analysis = await detector.run_analysis()

    assert analysis.errors and "did not finish" in analysis.errors[0]
    assert analysis.total_patterns == 0
