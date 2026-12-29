# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Librarian Assistant Agent for Web Research.

This agent performs web research using content_reach (youtube/reddit/web_page
by URL-aware routing), presents results with proper source attribution, and
stores quality information in the knowledge base for future reference.

Architecture: called by the orchestrator when local KB results are insufficient
or the query requires current/external data.
"""

import json
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List
from urllib.parse import urlparse

from agents.librarian_assistant_documents import build_document_metadata, storable_document
from autobot_shared.llm_response_failure import response_failed
from autobot_shared.logging_manager import get_logger
from autobot_shared.singleton_factory import lazy_singleton
from autobot_shared.ssot_constants import AgentThresholds
from autobot_shared.url_safety import host_matches
from config import config_manager
from knowledge.write_scope import internal_write_scope
from knowledge_base import get_knowledge_base
from services.llm_service import get_llm_service
from services.web_search_privacy import BLOCKED_MESSAGE, QueryBlocked

logger = get_logger(__name__)


def _source_for_url(url: str) -> str:
    """Route a URL to the appropriate content_reach source name.

    Returns "youtube" for YouTube URLs, "reddit" for Reddit URLs,
    "web_page" for everything else.  Robust to missing scheme.
    Uses domain-boundary matching so ``notyoutube.com`` → "web_page".
    """
    if "://" not in url:
        url = "https://" + url
    host = urlparse(url).netloc.lower()
    if host_matches(host, "youtube.com") or host_matches(host, "youtu.be"):
        return "youtube"
    if host_matches(host, "reddit.com"):
        return "reddit"
    return "web_page"


class LibrarianAssistant:
    """An agent that researches information using content_reach for extraction."""

    def __init__(self):
        """Initialize the Librarian Assistant Agent."""
        self.config = config_manager
        self.knowledge_base = None  # #18122: canonical instance resolved lazily
        self.llm = get_llm_service()

        # Configuration
        self.enabled = self.config.get_nested("librarian_assistant.enabled", True)
        self.max_search_results = self.config.get_nested("librarian_assistant.max_search_results", 5)
        self.max_content_length = self.config.get_nested("librarian_assistant.max_content_length", 2000)
        self.quality_threshold = self.config.get_nested(
            "librarian_assistant.quality_threshold", AgentThresholds.QUALITY_THRESHOLD
        )
        self.auto_store_quality = self.config.get_nested("librarian_assistant.auto_store_quality", True)

        # Trusted domains for content assessment
        self.trusted_domains = self.config.get_nested(
            "librarian_assistant.trusted_domains",
            [
                "wikipedia.org",
                "github.com",
                "stackoverflow.com",
                "medium.com",
                "arxiv.org",
                "nature.com",
                "sciencedirect.com",
                "ieee.org",
                "acm.org",
            ],
        )

    @staticmethod
    async def _emit(callback: Callable | None, event: Dict[str, Any]) -> None:
        """Fire a progress event if a callback is registered. Issue #1256."""
        if callback is None:
            return
        try:
            await callback(event)
        except Exception as exc:
            logger.warning("Progress callback error for event %s: %s", event, exc)

    async def search_web(
        self,
        query: str,
        search_engine: str = "duckduckgo",
        progress_callback: Callable | None = None,
    ) -> List[Dict[str, Any]]:
        """Search the web via the agent_loop search registry (#10932).

        Uses the registry fallback chain (SearXNG → Brave → content_reach).
        ``search_engine`` is kept in the signature for backwards compatibility
        but is no longer used to route requests.

        Args:
            query: Search query
            search_engine: Advisory / unused (registry selects provider)
            progress_callback: Optional async callable for progress events (#1256)

        Returns:
            List of search result dicts with ``url``, ``title``, ``snippet``
        """
        if not self.enabled:
            return []

        logger.info("Searching via registry, query of %d characters", len(query))
        await self._emit(
            progress_callback,
            {"event": "research:searching", "engine": search_engine, "query": query},
        )

        try:
            from agent_loop.search.registry import get_search_registry

            results = await get_search_registry().search(query, count=self.max_search_results)
            dicts = [r.to_dict() for r in results][: self.max_search_results]
            for item in dicts:
                await self._emit(
                    progress_callback,
                    {
                        "event": "research:result_found",
                        "url": item.get("url", ""),
                        "title": item.get("title", ""),
                        "snippet": (item.get("snippet") or "")[:300],
                    },
                )
            return dicts
        except QueryBlocked:
            raise  # research_query tells the person why
        except Exception as e:
            logger.error("Error during web search: %s", type(e).__name__)
            return []

    def _content_data_from_result(self, result: Any, url: str) -> Dict[str, Any]:
        """Map a ContentReachResult to the 8-key content_data shape. Issue #10932.

        Args:
            result: ContentReachResult from content_reach registry
            url: Original request URL (fallback when result.url is empty)

        Returns:
            content_data dict with url/title/description/content/domain/
            is_trusted/timestamp/content_length.
        """
        effective_url = result.url or url
        content = result.text or ""
        structured = result.structured or {}
        netloc = urlparse(effective_url).netloc.lower()

        title = structured.get("title") or netloc
        description = structured.get("description") or content[:200]

        is_trusted = any(host_matches(netloc, td) for td in self.trusted_domains) if netloc else False

        return {
            "url": effective_url,
            "title": title,
            "description": description,
            "content": content,
            "domain": netloc,
            "is_trusted": is_trusted,
            "timestamp": datetime.now(tz=timezone.utc).isoformat(),
            "content_length": len(content),
        }

    async def extract_content(self, url: str) -> Dict[str, Any] | None:
        """Extract content from a URL via content_reach (URL-aware routing). Issue #10932.

        Routes YouTube URLs to the "youtube" source, reddit.com URLs to
        "reddit", and everything else to "web_page".

        Args:
            url: URL to extract content from

        Returns:
            content_data dict or None on failure / empty content
        """
        from content_reach.base import ContentRequest
        from content_reach.registry import get_content_source_registry

        reg = get_content_source_registry()
        source = _source_for_url(url)
        if reg.get_chain(source) is None:
            from content_reach.bootstrap import register_default_sources

            register_default_sources(reg)

        try:
            result = await reg.fetch(source, ContentRequest(url=url, query=url, source=source))
        except Exception as exc:
            logger.error("content_reach extract failed for %s (%s): %s", url, source, exc)
            return None

        text = result.text or ""
        if not result.success or not text.strip():
            logger.info("No content extracted for %s via %s", url, source)
            return None

        logger.info("Extracted %d characters from %s via %s", len(text), url, source)
        return self._content_data_from_result(result, url)

    def _build_fallback_assessment(self, content_data: Dict[str, Any], error_msg: str | None = None) -> Dict[str, Any]:
        """Build fallback assessment when LLM fails (Issue #665: extracted helper)."""
        if error_msg:
            return {
                "score": 0.3,
                "reasoning": f"Error during assessment: {error_msg}",
                "recommendation": "review",
                "key_topics": [],
                "reliability_factors": {
                    "trusted_domain": False,
                    "content_quality": "unknown",
                    "information_density": "unknown",
                },
            }
        return {
            "score": 0.6 if content_data.get("is_trusted") else 0.4,
            "reasoning": "Automatic assessment - LLM response could not be parsed",
            "recommendation": "review",
            "key_topics": [],
            "reliability_factors": {
                "trusted_domain": content_data.get("is_trusted", False),
                "content_quality": "medium",
                "information_density": "medium",
            },
        }

    def _build_assessment_prompt(self, content_data: Dict[str, Any]) -> str:
        """Build the LLM prompt for content quality assessment.

        Args:
            content_data: Content data with text and metadata

        Returns:
            Formatted prompt string for LLM. Issue #620.
        """
        title = content_data.get("title", "N/A")
        domain = content_data.get("domain", "N/A")
        is_trusted = content_data.get("is_trusted", False)
        content_length = content_data.get("content_length", 0)
        content_sample = content_data.get("content", "")[:500]

        return (
            f"Please assess the quality and reliability of this web content for "
            f"inclusion in a knowledge base:\n\n"
            f"Title: {title}\n"
            f"Domain: {domain}\n"
            f"Is Trusted Domain: {is_trusted}\n"
            f"Content Length: {content_length} characters\n\n"
            f"Content Sample (first 500 chars):\n{content_sample}...\n\n"
            "Please evaluate on a scale of 0.0 to 1.0 based on:\n"
            "1. Factual accuracy and reliability\n"
            "2. Information completeness\n"
            "3. Source credibility\n"
            "4. Content structure and clarity\n"
            "5. Relevance and usefulness\n\n"
            "Respond in JSON format:\n"
            "{\n"
            '    "score": 0.0-1.0,\n'
            '    "reasoning": "Brief explanation of the assessment",\n'
            '    "recommendation": "store|review|reject",\n'
            '    "key_topics": ["list", "of", "main", "topics"],\n'
            '    "reliability_factors": {\n'
            '        "trusted_domain": true/false,\n'
            '        "content_quality": "high/medium/low",\n'
            '        "information_density": "high/medium/low"\n'
            "    }\n"
            "}"
        )

    def _parse_assessment_response(self, response: str, content_data: Dict[str, Any]) -> Dict[str, Any]:
        """Parse LLM response into assessment dictionary.

        Args:
            response: Raw LLM response string
            content_data: Original content data for fallback

        Returns:
            Parsed assessment dictionary. Issue #620.
        """
        try:
            assessment = json.loads(response)
            score = max(0.0, min(1.0, float(assessment.get("score", 0.5))))
            assessment["score"] = score
            return assessment
        except json.JSONDecodeError:
            logger.warning("Could not parse quality assessment JSON, using fallback")
            return self._build_fallback_assessment(content_data)

    async def assess_content_quality(self, content_data: Dict[str, Any]) -> Dict[str, Any]:
        """Assess the quality of extracted content using LLM. Issue #620.

        Args:
            content_data: Content data with text and metadata

        Returns:
            Quality assessment with score and reasoning
        """
        try:
            prompt = self._build_assessment_prompt(content_data)
            llm_response = await self.llm.chat([{"role": "user", "content": prompt}])
            if response_failed(llm_response, what="librarian content-quality assessment"):
                return self._build_fallback_assessment(content_data, "Content quality assessment failed")
            return self._parse_assessment_response(llm_response.content, content_data)
        except Exception as e:
            logger.error("Error assessing content quality: %s", e)
            return self._build_fallback_assessment(content_data, "Content quality assessment failed")

    async def store_in_knowledge_base(self, content_data: Dict[str, Any], assessment: Dict[str, Any]) -> bool:
        """Store quality content in the knowledge base.

        Args:
            content_data: Content data to store
            assessment: Quality assessment results

        Returns:
            True if stored successfully
        """
        try:
            document_content = await storable_document(content_data)
            if document_content is None:
                return False
            metadata = build_document_metadata(content_data, assessment)

            kb = self.knowledge_base or await get_knowledge_base()
            # add_document reports failure as {"status": "error"|"partial"|"timeout"}, which is truthy
            with internal_write_scope():
                result = await kb.add_document(document_content, metadata)
            if isinstance(result, dict) and result.get("status") == "success":
                logger.info("Stored content from %s in knowledge base", content_data.get("domain"))
                return True
            logger.error("Failed to store content from %s", content_data.get("url"))
            return False

        except Exception as e:
            logger.error("Error storing content in knowledge base: %s", e)
            return False

    def _should_store_content(self, assessment: Dict[str, Any], store_enabled: bool) -> bool:
        """Check if content should be stored (Issue #334 - extracted helper)."""
        if not store_enabled:
            return False
        if assessment.get("score", 0) < self.quality_threshold:
            return False
        return assessment.get("recommendation") == "store"

    async def _process_single_search_result(
        self,
        result: Dict[str, Any],
        store_quality_content: bool,
        stored_list: List[Dict[str, Any]],
        progress_callback: Callable | None = None,
    ) -> Dict[str, Any] | None:
        """Process single search result (Issue #334, #1256 - extracted helper)."""
        content = await self.extract_content(result["url"])
        if not content:
            return None

        await self._emit(
            progress_callback,
            {
                "event": "research:content_extracted",
                "url": content.get("url", ""),
                "content_preview": content.get("content", "")[:300],
            },
        )

        assessment = await self.assess_content_quality(content)
        content["quality_assessment"] = assessment

        await self._emit(
            progress_callback,
            {
                "event": "research:quality_assessed",
                "url": content.get("url", ""),
                "score": assessment.get("score", 0),
                "domain": content.get("domain", ""),
                "recommendation": assessment.get("recommendation", "review"),
            },
        )

        if self._should_store_content(assessment, store_quality_content):
            stored = await self.store_in_knowledge_base(content, assessment)
            if stored:
                stored_list.append(
                    {
                        "url": content["url"],
                        "title": content["title"],
                        "quality_score": assessment.get("score", 0),
                    }
                )
                await self._emit(
                    progress_callback,
                    {
                        "event": "research:stored",
                        "url": content.get("url", ""),
                        "title": content.get("title", ""),
                        "status": "verified",
                    },
                )
        return content

    def _build_source_entry(self, content: Dict[str, Any]) -> Dict[str, Any]:
        """Build source entry from content (Issue #334 - extracted helper)."""
        return {
            "title": content["title"],
            "url": content["url"],
            "domain": content["domain"],
            "is_trusted": content["is_trusted"],
            "quality_score": content.get("quality_assessment", {}).get("score", 0),
        }

    def _create_empty_research_results(self, query: str) -> Dict[str, Any]:
        """Create empty research results structure. Issue #620.

        Args:
            query: The research query

        Returns:
            Empty research results dictionary
        """
        return {
            "query": query,
            "timestamp": datetime.now(tz=timezone.utc).isoformat(),
            "search_results": [],
            "content_extracted": [],
            "stored_in_kb": [],
            "summary": "",
            "sources": [],
        }

    async def _extract_and_process_results(
        self,
        search_results: List[Dict[str, Any]],
        store_quality_content: bool,
        stored_list: List[Dict[str, Any]],
        progress_callback: Callable | None = None,
    ) -> List[Dict[str, Any]]:
        """Extract and process top search results. Issue #620, #1256.

        Args:
            search_results: List of search results
            store_quality_content: Whether to store quality content
            stored_list: List to append stored items to
            progress_callback: Optional async callable for progress events

        Returns:
            List of extracted content
        """
        extracted = []
        for result in search_results[:3]:
            content = await self._process_single_search_result(
                result, store_quality_content, stored_list, progress_callback
            )
            if content:
                extracted.append(content)
        return extracted

    async def research_query(
        self,
        query: str,
        store_quality_content: bool = None,
        progress_callback: Callable | None = None,
    ) -> Dict[str, Any]:
        """Research a query by searching the web and extracting content. Issue #620, #1256.

        Args:
            query: Research query
            store_quality_content: Whether to auto-store quality content
            progress_callback: Optional async callable fired at each research step

        Returns:
            Research results with sources and assessments
        """
        if not self.enabled:
            return {
                "enabled": False,
                "message": "Librarian Assistant is disabled",
            }

        if store_quality_content is None:
            store_quality_content = self.auto_store_quality

        research_results = self._create_empty_research_results(query)

        try:
            logger.info("Researching a query of %d characters", len(query))
            search_results = await self.search_web(query, progress_callback=progress_callback)
            research_results["search_results"] = search_results

            if not search_results:
                research_results["summary"] = "No search results found for the query."
                return research_results

            extracted_content = await self._extract_and_process_results(
                search_results,
                store_quality_content,
                research_results["stored_in_kb"],
                progress_callback,
            )
            research_results["content_extracted"] = extracted_content

            await self._finalize_research_results(query, extracted_content, research_results)
        except QueryBlocked:
            research_results["summary"] = BLOCKED_MESSAGE
        except Exception as e:
            logger.error("Error during research: %s", type(e).__name__)
            research_results["error"] = str(e)

        return research_results

    async def _finalize_research_results(
        self,
        query: str,
        extracted_content: List[Dict[str, Any]],
        research_results: Dict[str, Any],
    ) -> None:
        """Finalize research results with summary and sources. Issue #620.

        Args:
            query: The original research query
            extracted_content: List of extracted content items
            research_results: Results dict to update in place
        """
        if extracted_content:
            research_results["summary"] = await self._create_research_summary(query, extracted_content)
            research_results["sources"] = [self._build_source_entry(c) for c in extracted_content]
        elif research_results.get("search_results"):
            n = len(research_results["search_results"])
            research_results["summary"] = f"Found {n} result(s) but could not extract content."

        logger.info(
            "Research completed: %d sources analyzed, %d stored in KB",
            len(extracted_content),
            len(research_results["stored_in_kb"]),
        )

    async def _create_research_summary(self, query: str, content_list: List[Dict[str, Any]]) -> str:
        """Create a summary of research findings."""
        try:
            source_contents = []
            for i, content in enumerate(content_list, 1):
                quality_info = content.get("quality_assessment", {})
                source_contents.append(
                    f"Source {i} - {content['title']} ({content['domain']})\n"
                    f"Quality Score: {quality_info.get('score', 'N/A')}\n"
                    f"Content: {content['content'][:800]}...\n"
                )

            combined_content = "\n---\n".join(source_contents)

            prompt = (
                f'Based on the following web research results for the query "{query}", '
                "please provide a comprehensive summary that:\n\n"
                "1. Synthesizes the key information found\n"
                "2. Clearly attributes information to sources\n"
                "3. Notes any contradictions or uncertainties\n"
                "4. Highlights the most reliable information\n"
                "5. For decision or comparison queries, weighs visible metrics "
                "(headline gains such as price, speed, features, salary) against "
                "hidden metrics (long-term costs such as maintenance, complexity, "
                "stress, time, lock-in) — hidden metrics often decide the better "
                "option, so name any hidden metric that would flip the "
                "recommendation\n\n"
                f"Research Results:\n{combined_content}\n\n"
                "Please format your response to include:\n"
                "- Main findings with source attribution\n"
                "- Key facts and concepts discovered\n"
                "- Source reliability assessment\n"
                "- Trade-off analysis of visible vs hidden metrics "
                "(decision/comparison queries only)\n"
                "- Any limitations or gaps in the information\n\n"
                "Format sources as: [Source: Domain Name]"
            )

            llm_response = await self.llm.chat([{"role": "user", "content": prompt}])
            if response_failed(llm_response, what="librarian research summary"):
                return "Research completed but summary generation failed"
            return llm_response.content

        except Exception as e:
            logger.error("Error creating research summary: %s", e)
            return "Research completed but summary generation failed"


get_librarian_assistant = lazy_singleton(LibrarianAssistant)
