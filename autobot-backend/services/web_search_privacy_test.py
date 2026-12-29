# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``anonymize_requests`` and ``filter_adult_content`` on every search people run (#19225).

Each test drives a real search path and reads what would leave the process; only the
network, the browser and the search libraries are stand-ins.
"""

import json
import logging
import re
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import HTTPException

import a2a.pii_pipeline as pii_pipeline
import agent_loop.search.brave_provider as brave_mod
import agent_loop.search.searxng_provider as searxng_mod
import api.playwright as playwright_api
import config
import content_reach.sources.web_search as reach_search
from agent_loop.search.brave_provider import BraveSearchProvider
from agent_loop.search.config_declared_provider import ConfigDeclaredSearchProvider, SourceDefinition
from agent_loop.search.content_reach_provider import ContentReachSearchProvider
from agent_loop.search.registry import SearchProviderRegistry
from agent_loop.search.searxng_provider import SearXNGSearchProvider
from agents.librarian_assistant import LibrarianAssistant
from api.schemas_code import PlaywrightSearchRequest
from chat_workflow.tool_handler import ToolHandlerMixin
from content_reach.backends.browser import BrowserSearchBackend
from content_reach.base import ContentReachResult, ContentRequest
from content_reach.chain import outbound_request
from content_reach.registry import ContentSourceRegistry
from content_reach.sources import reddit as reach_reddit
from services import captcha_human_loop as captcha_loop
from services import web_research_config
from services.autoresearch import auto_research_agent
from services.autoresearch.auto_research_agent_test import _make_agent
from services.playwright_service import PlaywrightService
from services.research import routes as research_routes
from services.research.models import ResearchRequest
from services.web_research_config_test import FakeConfigManager
from services.web_search_privacy import BLOCKED_MESSAGE, QueryBlocked, outbound_query
from skills.builtin.community_growth import CommunityGrowthSkill
from source_attribution import SourceKind
from tests.search.conftest import FakeHTTPClient, FakeResponse

_QUERY = "mail from someone@example.com"
_MASKED = "mail from"
_BLOCKED = "card 4111111111111111"
_ON_OFF = [True, False]


@pytest.fixture
def saved(monkeypatch):
    """Call with True or False to save both settings that way."""
    manager = FakeConfigManager()
    monkeypatch.setattr(config, "config_manager", manager, raising=False)

    def save(on: bool) -> None:
        web_research_config.save_settings(manager, {"anonymize_requests": on, "filter_adult_content": on})

    return save


def _sent(on: bool) -> str:
    return _MASKED if on else _QUERY


def _registry(provider) -> SearchProviderRegistry:
    registry = SearchProviderRegistry()
    registry.register(provider)
    return registry


@pytest.mark.asyncio
@pytest.mark.parametrize("on", _ON_OFF)
async def test_registry_to_searxng(saved, monkeypatch, on):
    saved(on)
    client = FakeHTTPClient(FakeResponse(json_data={"results": []}))
    monkeypatch.setattr(searxng_mod, "get_http_client", lambda: client)
    provider = SearXNGSearchProvider(settings={"instance_url": "https://searx.local"})
    await _registry(provider).search(_QUERY)
    params = client.calls[0]["params"]
    assert (params["q"], params["safesearch"]) == (_sent(on), "2" if on else "0")


@pytest.mark.asyncio
@pytest.mark.parametrize("on", _ON_OFF)
async def test_registry_to_brave(saved, monkeypatch, on):
    saved(on)
    client = FakeHTTPClient(FakeResponse(json_data={"web": {"results": []}}))
    monkeypatch.setattr(brave_mod, "get_http_client", lambda: client)
    await _registry(BraveSearchProvider(settings=dict.fromkeys(["api_key"], "x"))).search(_QUERY)
    params = client.calls[0]["params"]
    assert (params["q"], params["safesearch"]) == (_sent(on), "strict" if on else "off")


@pytest.mark.asyncio
async def test_registry_does_not_send_a_blocked_query(saved):
    saved(True)
    provider = MagicMock(provider_name="stub", is_available=AsyncMock(return_value=True), search=AsyncMock())
    with pytest.raises(QueryBlocked):
        await _registry(provider).search(_BLOCKED)
    provider.search.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("on", _ON_OFF)
async def test_registry_asks_a_source_that_cannot_filter_only_while_the_filter_is_off(saved, monkeypatch, on):
    """A source an administrator declares in configuration has no safe search (#19225)."""
    saved(on)
    definition = SourceDefinition("declared", "general", "https://search.example.org", "q")
    declared = ConfigDeclaredSearchProvider(definition)
    declared.is_available, declared.search = AsyncMock(return_value=True), AsyncMock(return_value=["declared"])
    registry = _registry(declared)
    assert await registry.search("words") == ([] if on else ["declared"])
    assert declared.search.await_count == (0 if on else 1)
    filtering = MagicMock(provider_name="next", filters_adult_content=True, is_available=AsyncMock(return_value=True))
    filtering.search = AsyncMock(return_value=["next"])
    registry.register(filtering)
    assert await registry.search("words", provider="declared") == (["next"] if on else ["declared"])


async def _reach_fetch(monkeypatch, backend, query: str) -> ContentReachResult:
    """Run the real web_search chain reduced to one of its backends."""
    chain = reach_search.build_web_search_chain()
    chain.backends = [backend]
    monkeypatch.setattr(backend, "probe", AsyncMock(return_value=True))
    registry = ContentSourceRegistry()
    registry.register_chain(chain)
    return await registry.fetch("web_search", ContentRequest(query=query))


@pytest.mark.asyncio
@pytest.mark.parametrize("on", _ON_OFF)
async def test_content_reach_ddgs(saved, monkeypatch, on):
    saved(on)
    ddgs = MagicMock()
    ddgs.return_value.text.return_value = [{"title": "t", "href": "https://example.org", "body": "b"}]
    monkeypatch.setattr(reach_search, "DDGS", ddgs)
    await _reach_fetch(monkeypatch, reach_search.DdgsBackend(), _QUERY)
    call = ddgs.return_value.text.call_args
    assert (call.args[0], call.kwargs["safesearch"]) == (_sent(on), "on" if on else "off")


@pytest.mark.asyncio
@pytest.mark.parametrize("on", _ON_OFF)
async def test_content_reach_browser_search(saved, monkeypatch, on):
    saved(on)
    backend = BrowserSearchBackend(SourceKind.WEB_SEARCH)
    navigate = AsyncMock(return_value=ContentReachResult(success=True, source_type=None, backend_used="b"))
    monkeypatch.setattr(backend, "_navigate", navigate)
    monkeypatch.setattr("content_reach.backends.browser.ensure_public_url", AsyncMock())
    await _reach_fetch(monkeypatch, backend, _QUERY)
    params = parse_qs(urlparse(navigate.await_args.args[0].url).query)
    assert (params["q"], params["kp"]) == ([_sent(on)], ["1" if on else "-2"])


@pytest.mark.asyncio
async def test_content_reach_sends_nothing_for_a_blocked_query(saved, monkeypatch):
    saved(True)
    backend = reach_search.DdgsBackend()
    fetch = AsyncMock()
    monkeypatch.setattr(backend, "fetch", fetch)
    with pytest.raises(QueryBlocked):
        await _reach_fetch(monkeypatch, backend, _BLOCKED)
    fetch.assert_not_awaited()


def _playwright(monkeypatch) -> tuple:
    service = PlaywrightService()
    monkeypatch.setattr(service, "is_ready", AsyncMock(return_value=True))
    post = AsyncMock(return_value={"success": True, "results": []})
    monkeypatch.setattr(service, "_post_and_parse", post)
    return service, post


@pytest.mark.asyncio
@pytest.mark.parametrize("on", _ON_OFF)
async def test_playwright_service(saved, monkeypatch, on):
    saved(on)
    service, post = _playwright(monkeypatch)
    await service.search_web(_QUERY)
    payload = post.await_args.args[1]
    assert (payload["query"], payload["safe_search"]) == (_sent(on), on)


@pytest.mark.asyncio
async def test_playwright_service_refuses_a_blocked_query(saved, monkeypatch):
    saved(True)
    service, post = _playwright(monkeypatch)
    response = await service.search_web(_BLOCKED)
    assert (response["success"], response["error"]) == (False, BLOCKED_MESSAGE)
    post.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("on", _ON_OFF)
async def test_chat_browser_vm_fallback(saved, monkeypatch, on):
    saved(on)
    send = AsyncMock(return_value={"success": True, "result": {"text": "page text"}})
    monkeypatch.setattr("api.browser_mcp.send_to_browser_vm", send)
    await ToolHandlerMixin.__new__(ToolHandlerMixin)._web_search_via_browser_vm(_QUERY, "s")
    action, params = send.await_args_list[0].args
    query = parse_qs(urlparse(params["url"]).query)
    assert action == "navigate"
    assert (query["q"], query["kp"]) == ([_sent(on)], ["1" if on else "-2"])


@pytest.mark.asyncio
@pytest.mark.parametrize("fetch_full", [True, False])
async def test_chat_tells_the_person_why_a_query_was_not_sent(saved, monkeypatch, fetch_full):
    saved(True)
    monkeypatch.setattr("chat_workflow.tool_handler.permission_denial", AsyncMock(return_value=None))
    mixin = ToolHandlerMixin.__new__(ToolHandlerMixin)
    mixin._execute_web_search = AsyncMock()
    mixin._execute_web_search_full = AsyncMock()
    results: list = []
    call = {"name": "web_search", "params": {"query": _BLOCKED, "fetch_full": fetch_full}}
    messages = [m async for m in mixin._handle_web_search_tool(call, results)]
    assert (messages[-1].type, messages[-1].content) == ("error", BLOCKED_MESSAGE)
    assert results[-1]["error"] == BLOCKED_MESSAGE
    mixin._execute_web_search.assert_not_awaited()
    mixin._execute_web_search_full.assert_not_awaited()


@pytest.mark.asyncio
async def test_librarian_tells_the_person_why_a_query_was_not_sent(saved, monkeypatch):
    saved(True)
    registry = _registry(MagicMock(provider_name="stub", search=AsyncMock()))
    monkeypatch.setattr("agent_loop.search.registry.get_search_registry", lambda: registry)
    librarian = LibrarianAssistant.__new__(LibrarianAssistant)
    librarian.enabled, librarian.max_search_results, librarian.auto_store_quality = True, 3, False
    result = await librarian.research_query(_BLOCKED)
    assert result["summary"] == BLOCKED_MESSAGE
    assert result["search_results"] == []


@pytest.mark.asyncio
async def test_research_route_answers_a_blocked_question_with_the_reason(monkeypatch):
    orchestrator = MagicMock(research=AsyncMock(side_effect=QueryBlocked(BLOCKED_MESSAGE)))
    monkeypatch.setattr(research_routes, "_get_orchestrator", lambda _request: orchestrator)
    body = ResearchRequest(question=_BLOCKED)
    with pytest.raises(HTTPException) as refused:
        await research_routes.run_research(MagicMock(), body, {"user_id": "u-1", "role": "user"})
    assert (refused.value.status_code, refused.value.detail) == (400, BLOCKED_MESSAGE)


_SENT_UNCHANGED = [
    "git@github.com: Permission denied (publickey)",
    "host.docker.internal not resolving",
    "svc.cluster.local DNS timeout",
    ".env.local not loaded",
    "settings.local.json",
    "threading.local",
    "ping 8.8.8.8 fails",
    "192.168.1.1 router login",
    "1.3.6.1.2.1",
    "10.5.12.1",
    "HTTP 404 500 2024",
    "ports 443 80 8080 firewall",
    "Invalid token: TokenExpiredSignatureError",
    "password reset email not arriving",
    "password manager comparison",
    "/etc/passwd: Permission denied",
    "docker run -v $PWD:/app",
    "Access denied for user root (using password: YES)",
    "PWD=$(pwd) not expanding in Makefile",
    "OLDPWD=unset bash error",
    "echo pwd: command not found",
    "passwd: Authentication token manipulation error",
    "Enter password: hangs in ssh script",
    "password: Optional[str] pydantic validation",
    "password=None raises TypeError",
    "--password=<password> mysqldump",
    "password=<your password> placeholder in docs",
    "password={{ db_password }} undefined in ansible",
    "password=${DB_PASSWORD} empty in compose",
    "password=$DB_PASSWORD not expanded",
    "password=$1 in a shell script",
    "password=$DB_PASSWORD_1 not expanded",
    "curl login?password=<password>&user=me returns 401",
    "password=$password in php",
    "password=%s psycopg",
    "password: [Errno 13] in getpass",
    "password=*** in the log",
    "my password is not accepted",
    "password is 8 characters minimum",
    "secret: kubernetes.io/service-account-token",
    "token: https://login.example.com/common/oauth2",
    "secret: SecretsManagerSecretVersionStage",
    "token: CancellationTokenSource.Token usage",
    "commit 3f786850e387550fdab836ed7e6dc881de23001b reverted",
    "C++ 17",
    "UTC+2 2026",
    "+1 vote",
    "a+1234567890",
]


@pytest.mark.parametrize("query", _SENT_UNCHANGED)
def test_what_people_search_for_is_sent_unchanged(query):
    assert outbound_query(query, True) == query


@pytest.mark.parametrize(
    "query, sent",
    [
        ("who is someone@example.com at work", "who is at work"),
        ("call +1 555 123 4567 back", "call back"),
        ("is (555) 123-4567 spam", "is spam"),
        ("555-123-4567 owner", "owner"),
        ("device aa:bb:cc:dd:ee:ff offline", "device offline"),
        ("ring +371 2 123 4567 today", "ring today"),
        ("ring +371 21234567 today", "ring today"),
        ("ring +37121234567 today", "ring today"),
        (
            "mail +1-555-123-4567@sms.example.com bounces with error 550 relay denied",
            "mail bounces with error 550 relay denied",
        ),
    ],
)
def test_personal_details_are_dropped_from_the_query(query, sent):
    assert outbound_query(query, True) == sent


# Built from parts, so no literal here has the shape a secret scanner reports.
_REFUSED = [
    "why does " + "ghp" + "_" + "a1B2" * 9 + " fail",
    "sk" + "-ant-" + "a1B2" * 8,
    "github" + "_pat_" + "a1B2" * 8,
    "AKIA" + "ABCD" * 4 + " denied",
    "my password is " + "Tr0ub" + "4dor",
    "password: " + "correct" + "!horse no longer works",
    "-----BEGIN " + "RSA PRIVATE KEY-----",
    "pass" + "word=" + "hunter2024",
    "api_" + "key: " + "a1B2" * 6,
    "postgres://app:" + "s3cretpw" + "@db/app refused",
    "card 4111 1111 1111 1111",
    "card 4111111111111111",
    "record " + "-".join(["123", "45", "6789"]),
    "someone@example.com",
    "sk" + "_live_" + "a1B2" * 6,
    "rk" + "_test_" + "a1B2" * 6,
    "SECRET" + "_KEY=" + "a1B2" * 6,
    "AWS_SECRET" + "_ACCESS_KEY=" + "a1B2" * 10,
    "redis://:" + "s3cretpw" + "@cache:6379/0 timeout",
    "pass" + "word=" + "correcthorsebattery",
    "pass" + "word=" + "$uperSecret",
    "pass" + "word=" + "%tHisIsMine now",
    "pass" + "word=" + "[mySecret now",
    "pass" + "word=" + "<mySecret now",
    "pass" + "word=" + "*mySecret* now",
    "pass" + "word=" + "$SECRETlower now",
    "pass" + "word=" + "$A.foo",
    "pass" + "word=" + "{mySecret",
    "pass" + "wd: " + "abc",
    "api_" + "key=" + "abcdefgh" * 3,
    "x" * 2001,
]


@pytest.mark.parametrize("query", _REFUSED)
def test_keys_cards_and_id_numbers_are_not_sent(query):
    with pytest.raises(QueryBlocked):
        outbound_query(query, True)


@pytest.mark.asyncio
@pytest.mark.parametrize("on", _ON_OFF)
async def test_content_reach_reddit_and_hacker_news(saved, monkeypatch, on):
    saved(on)
    sent = []

    async def http_get(url, client=None, headers=None, params=None):
        sent.append(params)
        return MagicMock(status_code=503)

    monkeypatch.setattr(reach_reddit, "http_get", http_get)
    chain = reach_reddit.build_reddit_chain()
    chain.backends = chain.backends[:2]
    registry = ContentSourceRegistry()
    registry.register_chain(chain)
    await registry.fetch("reddit", ContentRequest(query=_QUERY))
    assert (sent[0]["q"], sent[0]["include_over_18"]) == (_sent(on), "off" if on else "on")
    assert sent[1]["query"] == _sent(on)


@pytest.mark.asyncio
@pytest.mark.parametrize("on", _ON_OFF)
async def test_a_provider_that_cannot_filter_is_skipped_while_filtering(saved, monkeypatch, on):
    saved(on)
    monkeypatch.setattr(web_research_config, "third_party_fast_paths_enabled", lambda: True)
    jina = reach_search.JinaSearchBackend()
    answer = ContentReachResult(success=True, source_type=SourceKind.WEB_SEARCH, backend_used="jina_search")
    monkeypatch.setattr(jina, "fetch", AsyncMock(return_value=answer))
    result = await _reach_fetch(monkeypatch, jina, "python")
    assert result.success is (not on)
    assert jina.fetch.await_count == (0 if on else 1)
    if on:
        assert "cannot filter" in result.metadata["error"]


def _logged(caplog, *names: str) -> str:
    for name in names:
        logging.getLogger(name).addHandler(caplog.handler)
        caplog.set_level(logging.DEBUG, logger=name)
    return names[0]


@pytest.mark.asyncio
async def test_a_refused_query_is_not_written_to_the_log(saved, monkeypatch, caplog):
    saved(True)
    _logged(caplog, "chat_workflow.tool_handler", "agents.librarian_assistant", "a2a.pii_pipeline")
    monkeypatch.setattr("chat_workflow.tool_handler.permission_denial", AsyncMock(return_value=None))
    mixin = ToolHandlerMixin.__new__(ToolHandlerMixin)
    call = {"name": "web_search", "params": {"query": _BLOCKED}}
    async for _ in mixin._handle_web_search_tool(call, []):
        pass
    registry = _registry(MagicMock(provider_name="stub", search=AsyncMock()))
    monkeypatch.setattr("agent_loop.search.registry.get_search_registry", lambda: registry)
    librarian = LibrarianAssistant.__new__(LibrarianAssistant)
    librarian.enabled, librarian.max_search_results, librarian.auto_store_quality = True, 3, False
    await librarian.research_query(_BLOCKED)
    assert "query_chars" in caplog.text
    assert "4111111111111111" not in caplog.text


@pytest.mark.asyncio
async def test_the_playwright_route_answers_a_refused_query_with_400(saved, monkeypatch):
    saved(True)
    service, post = _playwright(monkeypatch)
    monkeypatch.setattr(playwright_api, "search_web_embedded", service.search_web)
    with pytest.raises(HTTPException) as refused:
        await playwright_api.web_search(PlaywrightSearchRequest(query=_BLOCKED))
    assert (refused.value.status_code, refused.value.detail) == (400, BLOCKED_MESSAGE)
    post.assert_not_awaited()


def test_an_operator_pattern_overlapping_an_address_cuts_only_the_two(monkeypatch):
    monkeypatch.setattr(pii_pipeline, "_CUSTOMER_ID_RE", re.compile(r"ref CUST-\d+"))
    assert outbound_query("open ref CUST-42@example.com with billing", True) == "open with billing"


@pytest.mark.asyncio
async def test_a_query_the_registry_prepared_is_not_prepared_again(saved, monkeypatch):
    saved(True)
    once = ContentRequest(query="token: someone@example.com abcdefg1", prepared=True)
    assert outbound_request(once) is once
    seen = AsyncMock(return_value=ContentReachResult(success=True, source_type=None, backend_used="b"))
    monkeypatch.setattr("content_reach.registry.get_content_source_registry", lambda: MagicMock(fetch=seen))
    monkeypatch.setattr(ContentReachSearchProvider, "_ensure_registered", lambda self, _registry: None)
    await _registry(ContentReachSearchProvider()).search(_QUERY)
    request = seen.await_args.args[1]
    assert (request.query, request.prepared) == (_MASKED, True)


@pytest.mark.asyncio
async def test_auto_research_sends_the_prepared_topic(saved, monkeypatch):
    saved(True)
    arxiv, github = AsyncMock(return_value=[]), AsyncMock(return_value=[])
    monkeypatch.setattr(auto_research_agent, "_search_arxiv", arxiv)
    monkeypatch.setattr(auto_research_agent, "_search_github", github)
    agent = auto_research_agent.AutoResearchAgent.__new__(auto_research_agent.AutoResearchAgent)
    await agent._web_search(MagicMock(), _QUERY)
    assert (arxiv.await_args.args[1], github.await_args.args[1]) == (_MASKED, _MASKED)
    with pytest.raises(QueryBlocked):
        await agent._web_search(MagicMock(), _BLOCKED)
    assert (arxiv.await_count, github.await_count) == (1, 1)


@pytest.mark.asyncio
async def test_a_refused_query_ends_the_auto_research_session_with_the_reason():
    """No hypothesis or experiment is made from a search that was not sent."""
    runner = AsyncMock()
    session = await _make_agent(runner_mock=runner).run_experiment_loop(topic="x" * 2001, max_iterations=1)
    assert (session.status, session.error_message) == (auto_research_agent.SessionStatus.FAILED, BLOCKED_MESSAGE)
    assert session.hypotheses == [] and session.iterations_completed == 0
    runner.run_experiment.assert_not_awaited()


@pytest.mark.asyncio
async def test_community_growth_reddit_search_prepares_its_keywords(saved, monkeypatch):
    saved(True)
    reddit = MagicMock()
    reddit.subreddit.return_value.search.return_value = []
    skill = CommunityGrowthSkill.__new__(CommunityGrowthSkill)
    monkeypatch.setattr(skill, "_get_reddit_instance", lambda: (reddit, None))
    await skill._reddit_search({"subreddits": ["python"], "keywords": [_QUERY]})
    call = reddit.subreddit.return_value.search.call_args
    assert (call.args[0], call.kwargs["params"]) == (_MASKED, {"include_over_18": "off"})
    refused = await skill._reddit_search({"subreddits": ["python"], "keywords": [_BLOCKED]})
    assert refused == {"success": False, "error": BLOCKED_MESSAGE}


@pytest.mark.parametrize(
    "query",
    ["to" + "ken=" + "sk" + "-" + "a1B2" * 6, "postgres://app:" + "s3cretpw" + "@db/app"],
)
def test_each_refused_type_is_audited_once(monkeypatch, query):
    audit = MagicMock()
    monkeypatch.setattr(pii_pipeline.PIIPipeline, "_audit", audit)
    with pytest.raises(QueryBlocked):
        outbound_query(query, True)
    assert [c.args[0] for c in audit.call_args_list] == [pii_pipeline.PIIType.API_KEY]


@pytest.mark.asyncio
async def test_a_captcha_notice_carries_no_part_of_the_search(monkeypatch):
    published: list = []

    async def publish(_channel, _event, payload, **_kwargs):
        published.append(payload)

    monkeypatch.setattr(captcha_loop, "publish_event", publish)
    service = captcha_loop.CaptchaHumanLoop(timeout_seconds=0.01, enable_auto_solve=False)
    register = MagicMock(wraps=service._pending_details.register)
    monkeypatch.setattr(service._pending_details, "register", register)
    page = MagicMock(screenshot=AsyncMock(return_value=b"png"))
    consent = "https://consent.example.com/ml?continue=https://example.org/search?q=private+words#private"
    await service.request_human_intervention(page=page, url=consent)
    assert len(published) == 2
    assert "private" not in json.dumps(published) + str(register.call_args)
    assert published[0]["url"] == "https://consent.example.com/ml"
