# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#21129: two findings of one kind on one line stay two, from the analyzer to both readers.

Lives here, not under ``api/``, because this directory's conftest is what real-loads the analyzer.
"""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from api.codebase_analytics import analyzers as analyzers_mod
from api.codebase_analytics import problem_query
from api.codebase_analytics.endpoints import report as report_mod
from api.codebase_analytics.endpoints import stats as stats_mod
from api.codebase_analytics.problem_dedup import dedupe_same_location_problems
from api.codebase_analytics.problem_storage import _prepare_problem_document
from code_intelligence.performance_analyzer import PerformanceAnalyzer
from utils.chroma_shared_read import SharedRows

_ROOT = Path(".")


def _unclosed_files(source: Path) -> list[dict]:
    """What the analysis of a source finds in *source*, with the real analyzer behind it."""
    with (
        patch.object(analyzers_mod, "_analyzers_available", True),
        patch.object(analyzers_mod, "_performance_analyzer", PerformanceAnalyzer()),
    ):
        found = analyzers_mod._run_performance_analysis(str(source))
    return [p for p in found if "not scoped" in p["description"]]


@pytest.mark.asyncio
async def test_both_survive_analysis_storage_and_the_problems_read(tmp_path):
    """Two unclosed files on one line share type, line and description; the column differs."""
    source = tmp_path / "two.py"
    code = 'def f():\n    a = open("x"); b = open("y")\n'
    await asyncio.to_thread(source.write_text, code, encoding="utf-8")
    found = _unclosed_files(source)
    assert len(found) == 2 and found[0]["description"] == found[1]["description"]

    found = dedupe_same_location_problems(found, within_file=True)
    rows = [_prepare_problem_document(dict(p, file_path="two.py"), i, source_id="s")[2] for i, p in enumerate(found)]
    collection = object()
    for mod, reader in ((stats_mod, stats_mod), (report_mod, problem_query)):
        with (
            patch.object(mod, "get_code_collection", return_value=collection),
            patch.object(reader, "read_rows_as_seen", AsyncMock(return_value=SharedRows({"metadatas": rows}))),
            patch.object(reader, "filter_problems_by_file_existence", lambda problems, _root, _verdicts=None: problems),
        ):
            if mod is stats_mod:
                read = dedupe_same_location_problems(
                    await mod._fetch_problems_from_chromadb(collection, None, "s", _ROOT, None)
                )
            else:
                read = await mod._fetch_problems_from_chromadb("s", _ROOT)
        assert len(read) == 2, mod.__name__
