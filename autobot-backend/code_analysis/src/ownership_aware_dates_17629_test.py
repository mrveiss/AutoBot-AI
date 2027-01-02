# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Blame dates are aware, so they compare with the analysis's aware ``now`` (#17629).

The parser built naive dates; the recency score and the knowledge gaps compare them with
``datetime.now(tz=timezone.utc)``, which raised and failed the whole ownership analysis.
"""

import asyncio
from datetime import timezone

from code_analysis.src.ownership_analyzer import OwnershipAnalyzer

_EPOCH_2001 = 1_000_000_000  # long enough ago to be an inactive owner's last change

_BLAME = "\n".join(
    [
        "author Ada",
        "author-mail <ada@example.com>",
        f"author-time {_EPOCH_2001}",
        "\tfirst = 1",
        "author Ada",
        "author-mail <ada@example.com>",
        f"author-time {_EPOCH_2001}",
        "\tsecond = 2",
    ]
)


def test_parsed_blame_dates_are_aware_and_keep_their_instant():
    _, author_lines = OwnershipAnalyzer._parse_blame_output(_BLAME)

    date = author_lines["Ada"]["dates"][0]
    assert date.utcoffset() == timezone.utc.utcoffset(None)
    assert int(date.timestamp()) == _EPOCH_2001


async def test_the_analysis_scores_and_gaps_a_blamed_file(tmp_path, monkeypatch):
    await asyncio.to_thread((tmp_path / "module.py").write_text, "first = 1\nsecond = 2\n", encoding="utf-8")

    async def blame(_file_path, _root):
        return _BLAME

    async def no_cache(*_args, **_kwargs):
        return None

    analyzer = OwnershipAnalyzer()
    monkeypatch.setattr(analyzer, "_run_blame", blame)
    monkeypatch.setattr(analyzer, "_clear_cache", no_cache)
    monkeypatch.setattr(analyzer, "_cache_results", no_cache)

    result = await analyzer.analyze_ownership(str(tmp_path), patterns=["*.py"])

    assert result["expertise_scores"][0]["recency_score"] == 0.0
    assert "inactive_owner" in {gap["gap_type"] for gap in result["knowledge_gaps"]}
    assert result["file_ownership"][0]["last_modified"].endswith("+00:00")
