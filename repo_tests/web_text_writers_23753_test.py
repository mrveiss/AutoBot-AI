# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every way that stores web text uses the same content check (#23753).

The write modules are the ones ``kb_write_chokepoint_19517_test.py`` classifies, so a new one arrives there first.
Of those, a module that also names a page fetcher must name the check, or say here why it stores no fetched text.

BOUNDARY: names in the syntax tree of one module. A writer that is handed web text by another module is not seen.
"""

from __future__ import annotations

from repo_tests.kb_write_chokepoint_19517_test import REPO, WRITE_PATHS, _spelled

CHECKS = frozenset({"storable_page_text", "storable_document", "ingest_markdown", "CheckedPageText"})
FETCHERS = frozenset(
    {"WebFetcher", "FetchResult", "fetch_safe_url", "web_assistant", "research_query", "extract_with_page"}
)
_B = "autobot-backend/"
NO_FETCHED_TEXT_STORED = {
    _B + "api/knowledge_mcp.py": "its fetching tools only return; its write stores the caller's own text",
    _B + "tools/tool_registry.py": "its fetching tools only return; writes are dispatched to the write tools",
}
#: Writers the fetcher names do not find: they are handed the page.
CHECKED_WRITERS = frozenset(
    {
        _B + "services/web_research_policy.py",
        _B + "services/research/orchestrator.py",
        _B + "agents/web_researcher.py",
        _B + "agents/librarian_assistant.py",
        _B + "agents/kb_librarian/librarian.py",
        _B + "api/knowledge.py",
        _B + "api/knowledge_scrape.py",
        _B + "api/knowledge_extract.py",
        _B + "knowledge/connectors/web_crawler.py",
    }
)


def unchecked(sources: dict[str, str]) -> set[str]:
    """The modules of *sources* that name a fetcher or are listed as writers, and name no check."""
    return {
        path
        for path, source in sources.items()
        if path not in NO_FETCHED_TEXT_STORED
        and (path in CHECKED_WRITERS or _spelled(source, FETCHERS))
        and not _spelled(source, CHECKS)
    }


def stale_exemptions(sources: dict[str, str], writers) -> list[str]:
    """The exempt modules of *sources* that no longer write to the knowledge base or name no fetcher."""
    return sorted(p for p, source in sources.items() if p not in writers or not _spelled(source, FETCHERS))


def _read(paths) -> dict[str, str]:
    return {path: (REPO / path).read_text(encoding="utf-8") for path in paths}


def test_every_writer_of_web_text_names_the_check() -> None:
    found = unchecked(_read(set(WRITE_PATHS) | CHECKED_WRITERS))

    assert not found, (
        f"{sorted(found)} store into the knowledge base and handle fetched pages without the content check. "
        "Store what web_fetch.ingest.storable_page_text returns, or add the module to NO_FETCHED_TEXT_STORED."
    )


def test_every_exemption_still_writes_and_names_a_fetcher() -> None:
    stale = stale_exemptions(_read(NO_FETCHED_TEXT_STORED), WRITE_PATHS)

    assert not stale, f"{stale} no longer write or name no fetcher. Delete them from NO_FETCHED_TEXT_STORED."


def test_an_exemption_is_stale_once_the_module_stops_writing_or_fetching() -> None:
    fetching = {"planted.py": "page = WebFetcher.fetch(u)\n"}

    assert stale_exemptions(fetching, {"planted.py"}) == []
    assert stale_exemptions(fetching, set()) == ["planted.py"]
    assert stale_exemptions({"planted.py": "x = 1\n"}, {"planted.py"}) == ["planted.py"]


def test_the_detector_flags_a_planted_writer_and_passes_a_checked_one() -> None:
    bare = "async def f(kb, u):\n    page = await WebFetcher.fetch(u)\n    await kb.store_fact(page.markdown)\n"
    checked = bare.replace("page.markdown", "await storable_page_text(page.markdown, u)")

    assert unchecked({"planted.py": bare}) == {"planted.py"}
    assert unchecked({"planted.py": checked}) == set()
