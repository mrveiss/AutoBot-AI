# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every saved web research setting changes what the researcher does (#19225).

The search engines and the pages are stand-ins at the Playwright boundary; the researcher,
the shared rate limiter, the PII pipeline and the role table are the real ones.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlparse

import pytest
import pytest_asyncio

import agents.web_researcher as web_researcher
import config
import knowledge_base_factory
from agents.web_researcher import WebResearcher, WebResearchRequest
from agents.web_researcher_context import create_context
from autobot_shared.rate_limiter import RateLimiter
from autobot_shared.rate_limiter_window import WindowFailurePolicy
from knowledge.ownership import KnowledgeOwnership
from knowledge.search_filters import filter_for_user_id
from knowledge.write_scope import caller_write_scope
from security.secure_web_research import SecureWebResearch
from services import web_research_config
from services import web_research_policy as policy
from services.web_research_config_test import FakeConfigManager
from tests.helpers._fake_kb import FactsFakeKB

_HITS = [
    {"title": "Trusted documentation page", "url": "https://github.com/a", "domain": "github.com", "snippet": "s"},
    {"title": "Some other page title", "url": "https://example.org/b", "domain": "example.org", "snippet": "s"},
]


@pytest.fixture
def manager(monkeypatch) -> FakeConfigManager:
    fake = FakeConfigManager()
    monkeypatch.setattr(config, "config_manager", fake, raising=False)
    return fake


@pytest_asyncio.fixture(autouse=True)
async def local_daily_count(monkeypatch):
    """No Redis: the daily count is kept in this process, so each test starts at zero."""
    monkeypatch.setattr("autobot_shared.rate_limiter.get_async_redis_client", AsyncMock(return_value=None))
    limiter = RateLimiter(scope_prefix="test_daily", window_failure_policy=WindowFailurePolicy.LOCAL)
    monkeypatch.setattr(policy, "_daily_limiter", limiter)


class _RecordingKB(FactsFakeKB):
    """The real ``store_fact``, keeping what it would persist."""

    async def add_document(self, content, metadata=None, doc_id=None):
        return await self.store_fact(content, metadata, doc_id)


@pytest.fixture
def kb(monkeypatch) -> _RecordingKB:
    """Stands in for persistence and the duplicate check; ownership and reading are the real rules."""
    fake = _RecordingKB()
    fake.persisted = []
    fake.ownership_manager = KnowledgeOwnership(MagicMock())

    async def persist(fact_id, text, metadata, **_kwargs):
        fake.persisted.append({"content": text, "metadata": dict(metadata)})
        return {"status": "success", "fact_id": fact_id}

    monkeypatch.setattr(fake, "_check_for_duplicates", AsyncMock(return_value=None))
    monkeypatch.setattr(fake, "_store_and_vectorize_fact", persist)
    monkeypatch.setattr(knowledge_base_factory, "get_knowledge_base_or_none", AsyncMock(return_value=fake))
    return fake


@pytest.fixture
def opened(monkeypatch) -> list:
    """The addresses the browser is sent to."""
    urls: list = []

    async def goto(page, url, **_kwargs):
        urls.append(url)
        page.url = url

    monkeypatch.setattr(web_researcher, "guarded_goto", goto)
    return urls


def _page(adult_urls: tuple) -> MagicMock:
    page = MagicMock(url="")
    page.query_selector = AsyncMock(return_value=None)
    page.title = AsyncMock(return_value="results")
    page.close = AsyncMock()

    async def query_selector_all(selector):
        if selector.startswith("meta") and page.url in adult_urls:
            return [MagicMock(get_attribute=AsyncMock(return_value="RTA-5042-1996-1400-1577-RTA"))]
        return []

    page.query_selector_all = query_selector_all
    return page


def _context(adult_urls: tuple = ()) -> MagicMock:
    context = MagicMock(add_init_script=AsyncMock(), close=AsyncMock())
    context.new_page = AsyncMock(side_effect=lambda: _page(adult_urls))
    return context


def _researcher(settings: dict | None = None, adult_urls: tuple = (), hits: list | None = None) -> WebResearcher:
    researcher = WebResearcher(None if settings is None else {"enabled": True, **settings})
    researcher.own_contexts = []  # one for each anonymized search

    async def new_context(**_options):
        researcher.own_contexts.append(_context(adult_urls))
        return researcher.own_contexts[-1]

    researcher.browser = MagicMock(new_context=new_context)
    researcher.context = _context(adult_urls)
    researcher._random_delay = AsyncMock()
    researcher._respect_rate_limit = AsyncMock()
    researcher._extract_main_content = AsyncMock(return_value="How to lay out a page of documentation.")
    if hits is not None:
        researcher._search_all_engines = AsyncMock(side_effect=lambda *_: [dict(h) for h in hits])
    return researcher


def _sent_queries(urls: list) -> set:
    return {parse_qs(urlparse(u).query)["q"][0] for u in urls}


@pytest.mark.asyncio
@pytest.mark.parametrize("anonymize", [True, False])
async def test_anonymize_changes_what_is_sent_to_the_engines(opened, anonymize):
    researcher = _researcher({"anonymize_requests": anonymize, "store_results_in_kb": False})
    query = "mail from someone@example.com about 192.168.0.7"
    response = await researcher.search_web(query)
    sent = _sent_queries(opened)
    assert response["query"] == query and len(opened) == 3
    if anonymize:
        assert sent == {"mail from about 192.168.0.7"}
        [own] = researcher.own_contexts
        assert own.new_page.await_count == 3
        own.close.assert_awaited_once()
        researcher.context.new_page.assert_not_awaited()
    else:
        assert sent == {query}
        assert researcher.own_contexts == []
        assert researcher.context.new_page.await_count == 3


@pytest.mark.asyncio
async def test_searches_that_overlap_share_no_cookies(opened):
    """The second one starts and ends while the first waits, as on a CAPTCHA (#19225)."""
    researcher = _researcher({"anonymize_requests": True, "store_results_in_kb": False})
    waiting, go_on = asyncio.Event(), asyncio.Event()

    async def engine(query, _count):
        await web_researcher.open_page(researcher.context)
        if query == "first":
            waiting.set()
            await go_on.wait()
            assert not researcher.own_contexts[0].close.await_count
            await web_researcher.open_page(researcher.context)
        return []

    researcher._search_duckduckgo = researcher._search_bing = researcher._search_google = engine
    first = asyncio.create_task(researcher.search_web("first"))
    await waiting.wait()
    await researcher.search_web("second")
    go_on.set()
    assert (await first)["status"] == "success"
    assert [c.new_page.await_count for c in researcher.own_contexts] == [6, 3]
    assert [c.close.await_count for c in researcher.own_contexts] == [1, 1]


@pytest.mark.asyncio
async def test_a_search_keeps_the_anonymity_it_started_with(opened, monkeypatch):
    """Another request turns the setting off while this one waits for the daily limit."""
    researcher = _researcher({"anonymize_requests": True, "store_results_in_kb": False})
    admit = policy.admit_search

    async def slow_admit(*args):
        answer = await admit(*args)
        researcher.config["anonymize_requests"] = False
        return answer

    monkeypatch.setattr(policy, "admit_search", slow_admit)
    await researcher.search_web("page")
    researcher.context.new_page.assert_not_awaited()
    assert len(researcher.own_contexts) == 1


@pytest.mark.asyncio
async def test_two_first_searches_start_one_browser(opened):
    researcher = _researcher({"anonymize_requests": False, "store_results_in_kb": False})
    browser, researcher.browser = researcher.browser, None

    async def start():
        await asyncio.sleep(0)
        researcher.browser = browser

    researcher.initialize = AsyncMock(side_effect=start)
    await asyncio.gather(researcher.search_web("first"), researcher.search_web("second"))
    researcher.initialize.assert_awaited_once()


@pytest.mark.asyncio
async def test_an_own_context_that_cannot_be_set_up_is_closed():
    context = MagicMock(add_init_script=AsyncMock(side_effect=RuntimeError("down")), close=AsyncMock())
    browser = MagicMock(new_context=AsyncMock(return_value=context))
    with pytest.raises(RuntimeError):
        await create_context(browser, web_researcher.BrowserFingerprint().get_fingerprint())
    context.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_failed_page_is_logged_without_its_query(opened, monkeypatch):
    log = MagicMock()
    monkeypatch.setattr(web_researcher, "logger", log)
    monkeypatch.setattr(web_researcher, "guarded_goto", AsyncMock(side_effect=RuntimeError("at ?q=private+words")))
    await _researcher({})._scrape_page_content("https://example.org/find?q=private+words")
    logged = str(log.error.call_args)
    assert "https://example.org/find" in logged and "private" not in logged


@pytest.mark.asyncio
async def test_an_own_context_is_closed_when_the_search_fails(opened):
    researcher = _researcher({"anonymize_requests": True})
    researcher._search_all_engines = AsyncMock(side_effect=RuntimeError("down"))
    assert (await researcher.search_web("page"))["status"] == "error"
    researcher.own_contexts[0].close.assert_awaited_once()


@pytest.mark.asyncio
async def test_anonymize_does_not_send_a_query_the_pipeline_blocks(opened):
    response = await _researcher({"anonymize_requests": True}).search_web("card 4111111111111111")
    assert response["status"] == "blocked_query"
    assert opened == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "filtering, expected",
    [(True, {"kp": "1", "adlt": "strict", "safe": "active"}), (False, {"kp": "-2", "adlt": "off", "safe": "off"})],
)
async def test_adult_filter_sets_each_engines_safe_search(opened, filtering, expected):
    await _researcher({"filter_adult_content": filtering, "store_results_in_kb": False}).search_web("python")
    sent = {k: v[0] for u in opened for k, v in parse_qs(urlparse(u).query).items() if k != "q"}
    assert sent == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("filtering", [True, False])
async def test_adult_rated_page_is_dropped_only_while_filtering(opened, filtering):
    settings = {"filter_adult_content": filtering, "store_results_in_kb": False, "min_result_quality": 0.0}
    researcher = _researcher(settings, adult_urls=("https://example.org/b",), hits=_HITS)
    urls = {r["url"] for r in (await researcher.search_web("page"))["results"]}
    assert ("https://example.org/b" in urls) is (not filtering)
    assert "https://github.com/a" in urls


@pytest.mark.asyncio
@pytest.mark.parametrize("floor, kept", [(0.7, 1), (0.5, 2)])
async def test_results_below_the_saved_quality_floor_are_dropped(opened, floor, kept):
    researcher = _researcher({"min_result_quality": floor, "store_results_in_kb": False}, hits=_HITS)
    assert len((await researcher.search_web("page"))["results"]) == kept


@pytest.mark.asyncio
async def test_the_run_after_the_daily_limit_is_refused_across_researchers(opened):
    settings = {"daily_research_limit": 2, "store_results_in_kb": False}
    for _ in range(2):
        assert (await _researcher(settings, hits=_HITS).search_web("page"))["status"] == "success"
    last = _researcher(settings, hits=_HITS)
    response = await last.search_web("page")
    assert response["status"] == "daily_limit_reached"
    assert "daily web research limit of 2" in response["message"]
    last._search_all_engines.assert_not_awaited()
    assert (await last.research_query("page"))["error"] == response["message"]
    structured = await last.perform_research(WebResearchRequest(query="page"))
    assert (structured.success, structured.summary) == (False, response["message"])
    tools = await last.research_specific_tools(WebResearchRequest(query="page"))
    assert tools["summary"] == response["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("role, stored", [("editor", 2), ("operator", 2), ("admin", 2), ("user", 0), (None, 0)])
async def test_results_are_saved_only_for_a_requester_who_may_write(opened, kb, role, stored):
    researcher = _researcher({"store_results_in_kb": True}, hits=_HITS)
    with caller_write_scope("u-1", None, role):
        response = await researcher.search_web("page")
    assert len(kb.persisted) == stored
    assert response["kb_storage_count"] == stored
    assert response["status"] == "success" and len(response["results"]) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["editor", "admin"])
async def test_a_saved_page_is_read_by_the_requester_and_nobody_else(opened, kb, role):
    researcher = _researcher({"store_results_in_kb": True}, hits=_HITS)
    with caller_write_scope("u-1", "org-1", role):
        await researcher.search_web("page")
    assert {fact["metadata"]["owner_id"] for fact in kb.persisted} == {"u-1"}
    assert len(await filter_for_user_id(kb.persisted, kb, "u-1", "org-1")) == 2
    assert await filter_for_user_id(kb.persisted, kb, "u-2", "org-1") == []


@pytest.mark.asyncio
async def test_a_page_the_content_check_refuses_is_not_saved(opened, kb, monkeypatch):
    firewall = MagicMock(inspect=AsyncMock(return_value=SimpleNamespace(blocked=True, escalated=False)))
    monkeypatch.setattr("security.content_firewall.get_content_firewall", lambda: firewall)
    with caller_write_scope("u-1", None, "editor"):
        response = await _researcher({"store_results_in_kb": True}, hits=_HITS).search_web("page")
    assert (kb.persisted, response["kb_storage_count"]) == ([], 0)
    assert firewall.inspect.await_count == 2


@pytest.mark.asyncio
async def test_nothing_is_saved_without_a_requester(opened, kb):
    await _researcher({"store_results_in_kb": True}, hits=_HITS).search_web("page")
    assert kb.persisted == []


@pytest.mark.asyncio
@pytest.mark.parametrize("store, saved", [(True, 2), (False, 0)])
async def test_completed_research_reaches_the_kb_only_when_on(opened, kb, store, saved):
    researcher = _researcher({"store_results_in_kb": store}, hits=_HITS)
    with caller_write_scope("u-1", None, "editor"):
        assert (await researcher.conduct_research("page"))["status"] == "success"
    assert len(kb.persisted) == saved


@pytest.mark.asyncio
async def test_a_connection_test_saves_nothing_counts_nothing_and_really_goes_out(opened, kb):
    researcher = _researcher({"store_results_in_kb": True, "daily_research_limit": 1}, hits=_HITS)
    with caller_write_scope("u-1", None, "admin"):
        for _ in range(2):
            response = await researcher.conduct_research("page", connection_test=True)
            assert response["status"] == "success" and not response.get("from_cache")
        assert kb.persisted == []
        assert researcher._search_all_engines.await_count == 2
        assert (await researcher.search_web("page"))["status"] == "success"


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["nmap", "other-tool"])
async def test_a_refused_search_is_passed_through_by_the_tool_answers(opened, tool):
    researcher = _researcher({"daily_research_limit": 1, "store_results_in_kb": False}, hits=_HITS)
    await researcher.search_web("page")
    guide = await researcher.get_tool_installation_guide(tool)
    assert guide["success"] is False and "daily web research limit" in guide["error"]
    tools = await researcher.research_specific_tools(WebResearchRequest(query=tool))
    assert tools["success"] is False and "daily web research limit" in tools["summary"]


@pytest.mark.asyncio
async def test_a_failed_search_is_not_reported_as_a_success(opened):
    researcher = _researcher({"store_results_in_kb": False}, hits=_HITS)
    researcher._search_all_engines.side_effect = RuntimeError("no browser")
    structured = await researcher.perform_research(WebResearchRequest(query="page"))
    assert (structured.success, structured.summary) == (False, "Web search failed")
    tools = await researcher.research_specific_tools(WebResearchRequest(query="page"))
    assert (tools["success"], tools["summary"]) == (False, "Web search failed")


@pytest.mark.asyncio
async def test_an_answer_that_ends_after_a_settings_change_is_not_served_again(opened):
    researcher = _researcher({"filter_adult_content": False, "store_results_in_kb": False}, hits=_HITS)

    async def _changed_meanwhile(query, max_results):
        researcher.apply_settings({"filter_adult_content": True})
        return [dict(hit) for hit in _HITS]

    researcher._search_all_engines.side_effect = _changed_meanwhile
    await researcher.conduct_research("page")
    assert not (await researcher.conduct_research("page")).get("from_cache")


@pytest.mark.asyncio
async def test_a_researcher_built_without_settings_follows_what_is_saved(manager, opened):
    researcher = _researcher(hits=_HITS)
    web_research_config.save_settings(manager, {"quality_threshold": 0.7, "store_results_in_kb": False})
    assert len((await researcher.search_web("page"))["results"]) == 1
    web_research_config.save_settings(manager, {"enabled": False})
    assert (await researcher.search_web("page"))["status"] == "disabled"


@pytest.mark.asyncio
async def test_a_cached_answer_is_dropped_when_the_settings_change(manager, opened):
    researcher = _researcher(hits=_HITS)
    web_research_config.save_settings(manager, {"quality_threshold": 0.5, "store_results_in_kb": False})
    assert len((await researcher.research_query("page"))["sources"]) == 2
    web_research_config.save_settings(manager, {"quality_threshold": 0.7})
    assert len((await researcher.research_query("page"))["sources"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", [True, False])
async def test_the_saved_confirmation_setting_reaches_the_gate(manager, saved):
    web_research_config.save_settings(manager, {"require_user_confirmation": saved})
    secure = SecureWebResearch()
    risk = {"safe": True, "risk_level": "medium", "warnings": [], "sanitized_query": "q", "threats_detected": []}
    secure.input_validator = SimpleNamespace(validate_research_query=lambda _query: risk)
    secure.research_integration.conduct_research = AsyncMock(return_value={"status": "failed"})
    result = await secure.conduct_secure_research("q")
    assert result.get("confirmation_required", False) is saved
    assert secure.research_integration.conduct_research.await_count == (0 if saved else 1)
