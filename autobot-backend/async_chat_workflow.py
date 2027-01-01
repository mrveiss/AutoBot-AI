#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Async Chat Workflow using modern dependency injection and async patterns
Replaces SimpleChatWorkflow with proper async architecture
"""

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List

from autobot_shared.embedding_model import SearchFailedError
from autobot_shared.logging_manager import get_logger
from autobot_shared.retry_mechanism import RetryPolicy, RetryStrategy, with_retry
from autobot_shared.singleton_factory import lazy_singleton
from constants.threshold_constants import TimingConstants
from dependency_container import inject_services
from exceptions import LLMResponseError
from knowledge.identical_passages import VISIBILITY_OVERFETCH, one_place_per_text
from knowledge.quarantine import RESEARCH_QUARANTINE_FILTER as _RESEARCH_QUARANTINE_FILTER
from knowledge.search import map_kb_result_to_dict
from knowledge.search_filters import filter_for_user_id
from knowledge_base_factory import get_knowledge_base_or_none
from llm_shared.models import LLMResponse  # Phase 2D #3185

logger = get_logger(__name__)
_CHAT_WORKFLOW_TIMEOUT_S = 25.0  # hang protection; one value for the wait and its message (#18056)

# Performance optimization: O(1) lookup for message classification keywords (Issue #326)
TERMINAL_KEYWORDS = {"terminal", "command", "bash", "shell", "run"}
DESKTOP_KEYWORDS = {"desktop", "gui", "window", "screen"}
SYSTEM_KEYWORDS = {"system", "config", "install", "setup"}
RESEARCH_KEYWORDS = {"research", "find", "search", "investigate"}


# #19649: an error *response* is not retried. ``LLMResponse.error`` is a bare string that
# does not say transient from permanent, and ``chat()`` has already walked its provider
# fallback chain, so retrying multiplies spend on a persistent error. Timeouts and
# connection errors still retry.
_LLM_CALL_RETRY_POLICY = RetryPolicy(
    max_attempts=3,
    base_delay=1.0,
    max_delay=10.0,
    strategy=RetryStrategy.EXPONENTIAL_BACKOFF,
    non_retryable_exceptions=RetryPolicy.non_retryable_exceptions + (LLMResponseError,),
)


class ChatMessageType(Enum):
    """Message classification types"""

    GENERAL_QUERY = "general_query"
    TERMINAL_TASK = "terminal_task"
    DESKTOP_TASK = "desktop_task"
    SYSTEM_TASK = "system_task"
    RESEARCH_NEEDED = "research_needed"


class KnowledgeStatus(Enum):
    """Knowledge availability status"""

    FOUND = "found"
    PARTIAL = "partial"
    MISSING = "missing"
    SEARCH_FAILED = "search_failed"  # #22373: the search could not run; not the same as MISSING
    BYPASSED = "bypassed"


@dataclass
class WorkflowMessage:
    """Structured workflow message.

    Issue #650: Added unique `id` field for message deduplication and tracking.
    """

    type: str  # thought, planning, debug, utility, sources, json, response
    content: str
    id: str = field(default_factory=lambda: str(uuid.uuid4()))  # Issue #650: Unique ID
    timestamp: float = field(default_factory=time.time)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for API response"""
        return {
            "id": self.id,  # Issue #650: Include ID for frontend deduplication
            "type": self.type,
            "content": (self.content),  # Changed from 'text' to 'content' for frontend compatibility
            "sender": "assistant",
            "timestamp": time.strftime("%H:%M:%S", time.localtime(self.timestamp)),
            "created_at": self.timestamp,  # #21904: epoch seconds, so a rebuilt message keeps its real time
            "metadata": self.metadata,
        }


@dataclass
class ChatWorkflowResult:
    """Complete workflow result"""

    response: str
    message_type: ChatMessageType
    knowledge_status: KnowledgeStatus
    kb_results: List[Dict[str, Any]] = field(default_factory=list)
    sources: List[Dict[str, Any]] = field(default_factory=list)
    processing_time: float = 0.0
    workflow_steps: List[Dict[str, Any]] = field(default_factory=list)
    workflow_messages: List[WorkflowMessage] = field(default_factory=list)
    librarian_engaged: bool = False
    mcp_used: bool = False
    conversation_id: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for API response"""
        return {
            "response": self.response,
            "message_type": self.message_type.value,
            "knowledge_status": self.knowledge_status.value,
            "kb_results": self.kb_results,
            "sources": self.sources,
            "kb_results_count": len(self.kb_results),
            "processing_time": self.processing_time,
            "workflow_steps": self.workflow_steps,
            "workflow_messages": [msg.to_dict() for msg in self.workflow_messages],
            "librarian_engaged": self.librarian_engaged,
            "mcp_used": self.mcp_used,
            "conversation_id": self.conversation_id,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        }


class AsyncChatWorkflow:
    """
    Async chat workflow with dependency injection and modern async patterns
    """

    def __init__(self):
        """Initialize async chat workflow with message tracking."""
        self.workflow_messages: List[WorkflowMessage] = []
        self._start_time: float = 0

    async def add_workflow_message(self, msg_type: str, content: str, **metadata) -> None:
        """Add workflow message with proper structure"""
        message = WorkflowMessage(type=msg_type, content=content, metadata=metadata)

        self.workflow_messages.append(message)
        logger.info("WORKFLOW MESSAGE (%s): %s", msg_type, content)

    @with_retry(RetryPolicy(max_attempts=3, base_delay=1.0, max_delay=5.0, strategy=RetryStrategy.EXPONENTIAL_BACKOFF))
    @inject_services(llm="llm", config="config")
    async def process_chat_message(
        self, user_message: str, chat_id: str = "default", llm=None, config=None, user_id: str | None = None
    ) -> ChatWorkflowResult:
        """
        Process chat message through complete workflow with dependency injection.

        Issue #281: Refactored from 152 lines to use extracted helper methods
        for each workflow stage. #16665: ``user_id`` is the user the KB is read as; none means no KB facts.
        """
        self._start_time = time.time()
        self.workflow_messages.clear()
        workflow_steps: List[Dict[str, Any]] = []

        try:
            # Stage 1: Initialize and classify
            await self._workflow_initialize(workflow_steps)
            message_type = await self._workflow_classify(user_message, workflow_steps)

            # Stage 2: Knowledge search
            knowledge_status, kb_results = await self._workflow_knowledge_search(user_message, user_id)

            # Stage 3: LLM response generation (grounded with KB results, #10732)
            llm_response = await self._workflow_llm_generate(user_message, llm, workflow_steps, kb_results, chat_id)

            # Stage 4: Build and return result
            return self._build_success_result(
                llm_response,
                message_type,
                knowledge_status,
                kb_results,
                workflow_steps,
                chat_id,
            )

        except Exception as e:
            return await self._build_error_result(e, workflow_steps, chat_id)

    async def _workflow_initialize(self, workflow_steps: List[Dict[str, Any]]) -> None:
        """Initialize workflow with status messages. Issue #281: Extracted helper."""
        await self.add_workflow_message("thought", "🤔 I'm analyzing your message...", step="initialization")
        workflow_steps.append(
            {
                "step": "initialization",
                "status": "completed",
                "timestamp": time.time(),
            }
        )
        await self.add_workflow_message("planning", "📋 Planning my response approach...", step="planning")

    async def _workflow_classify(self, user_message: str, workflow_steps: List[Dict[str, Any]]) -> ChatMessageType:
        """Classify message and log workflow step. Issue #281: Extracted helper."""
        await self.add_workflow_message("debug", "🔍 WORKFLOW: Classifying message type...", step="classification")
        message_type = await self._classify_message(user_message)
        await self.add_workflow_message(
            "utility",
            f"✅ Classified as: {message_type.value}",
            step="classification",
            result=message_type.value,
        )
        workflow_steps.append(
            {
                "step": "classification",
                "result": message_type.value,
                "timestamp": time.time(),
            }
        )
        return message_type

    async def _workflow_knowledge_search(
        self,
        query: str,
        user_id: str | None = None,
    ) -> tuple[KnowledgeStatus, List[Dict[str, Any]]]:
        """Search knowledge base using the canonical KB facade. Issue #10715."""
        await self.add_workflow_message("debug", "🔍 WORKFLOW: Searching knowledge base...", step="knowledge_search")
        knowledge_status, kb_results = await self._execute_kb_search(query, user_id)
        await self.add_workflow_message(
            "utility",
            "📚 Knowledge base search completed",
            step="knowledge_search",
            results_count=len(kb_results),
        )
        return knowledge_status, kb_results

    async def _execute_kb_search(
        self,
        query: str,
        user_id: str | None = None,
    ) -> tuple[KnowledgeStatus, List[Dict[str, Any]]]:
        """Call the KB facade and map results; returns (status, results). Issue #10715.

        #16665: results are filtered to what *user_id* may read; no user id yields none.
        """
        try:
            kb = await get_knowledge_base_or_none()
            if kb is None:
                logger.warning("Knowledge base unavailable; skipping search for query: %.80s", query)
                return KnowledgeStatus.MISSING, []
            raw: List[Dict[str, Any]] = await kb.search(
                query=query, top_k=5 * VISIBILITY_OVERFETCH, filters=_RESEARCH_QUARANTINE_FILTER
            )
            raw = one_place_per_text(await filter_for_user_id(raw or [], kb, user_id), 5)
            if not raw:
                return KnowledgeStatus.MISSING, []
            results = [map_kb_result_to_dict(r) for r in raw]  # Issue #10740
            return KnowledgeStatus.FOUND, results
        except SearchFailedError as exc:
            logger.error("Knowledge base search failed: %s", exc)
            return KnowledgeStatus.SEARCH_FAILED, []
        except Exception as exc:  # safe fallback (#20384): scoped view, never audited, no leak
            logger.error("Knowledge base search failed: %s", exc)
            return KnowledgeStatus.MISSING, []

    async def _workflow_llm_generate(
        self,
        user_message: str,
        llm,
        workflow_steps: List[Dict[str, Any]],
        kb_results: List[Dict[str, Any]] | None = None,
        chat_id: str | None = None,
    ) -> LLMResponse:
        """Generate LLM response and log workflow step. Issue #281: Extracted helper."""
        await self.add_workflow_message("thought", "🧠 Generating response using LLM...", step="llm_generation")
        await self.add_workflow_message("debug", "🔗 WORKFLOW: Connecting to Ollama...", step="llm_connection")
        llm_response = await self._generate_llm_response(user_message, llm, kb_results or [], chat_id)
        await self.add_workflow_message(
            "utility",
            "✅ LLM response received",
            step="llm_generation",
            response_length=len(llm_response.content),
            model=llm_response.model,
            processing_time=llm_response.processing_time,
        )
        workflow_steps.append(
            {
                "step": "llm_generation",
                "model": llm_response.model,
                "tokens_used": llm_response.tokens_used,
                "processing_time": llm_response.processing_time,
                "timestamp": time.time(),
            }
        )
        return llm_response

    def _build_success_result(
        self,
        llm_response: LLMResponse,
        message_type: ChatMessageType,
        knowledge_status: KnowledgeStatus,
        kb_results: List[Dict[str, Any]],
        workflow_steps: List[Dict[str, Any]],
        chat_id: str,
    ) -> ChatWorkflowResult:
        """Build successful workflow result. Issue #281: Extracted helper."""
        processing_time = time.time() - self._start_time
        logger.info("Chat workflow completed in %.2fs", processing_time)
        return ChatWorkflowResult(
            response=llm_response.content,
            message_type=message_type,
            knowledge_status=knowledge_status,
            kb_results=kb_results,
            sources=[],
            processing_time=processing_time,
            workflow_steps=workflow_steps,
            workflow_messages=self.workflow_messages.copy(),
            librarian_engaged=False,
            mcp_used=False,
            conversation_id=chat_id,
        )

    async def _build_error_result(
        self, error: Exception, workflow_steps: List[Dict[str, Any]], chat_id: str
    ) -> ChatWorkflowResult:
        """Build error workflow result. Issue #281: Extracted helper."""
        await self.add_workflow_message(
            "debug",
            f"❌ WORKFLOW: Error occurred: {str(error)}",
            step="error_handling",
            error=str(error),
        )
        processing_time = time.time() - self._start_time
        return ChatWorkflowResult(
            response=(f"I apologize, but I encountered an error while processing your message:" f"{str(error)}"),
            message_type=ChatMessageType.GENERAL_QUERY,
            knowledge_status=KnowledgeStatus.BYPASSED,
            processing_time=processing_time,
            workflow_steps=workflow_steps,
            workflow_messages=self.workflow_messages.copy(),
            conversation_id=chat_id,
        )

    async def _classify_message(self, message: str) -> ChatMessageType:
        """Classify message type (simplified implementation)"""
        message_lower = message.lower()

        # Simple keyword-based classification
        if any(word in message_lower for word in TERMINAL_KEYWORDS):
            return ChatMessageType.TERMINAL_TASK
        elif any(word in message_lower for word in DESKTOP_KEYWORDS):
            return ChatMessageType.DESKTOP_TASK
        elif any(word in message_lower for word in SYSTEM_KEYWORDS):
            return ChatMessageType.SYSTEM_TASK
        elif any(word in message_lower for word in RESEARCH_KEYWORDS):
            return ChatMessageType.RESEARCH_NEEDED
        else:
            return ChatMessageType.GENERAL_QUERY

    @staticmethod
    async def _budget_kb_context(kb_results: List[Dict[str, Any]]) -> str:
        """Budget KB context via ContextWindowManager (#10735/#10837).

        Delegates to the shared budget_grounded_context helper
        (services/knowledge/grounding.py) with model_name=None so the YAML default
        model budget applies.  Returns empty string when kb_results is empty.
        """
        from services.knowledge.service import budget_grounded_context

        # budget_grounded_context returns (context_str, effective_kb_results).
        # _budget_kb_context only needs the string; discard the list (#10837).
        # Copies: a quarantine scrubs the dicts it is given, and a retry rebuilds from these (#23706).
        context, _ = await budget_grounded_context([dict(r) for r in kb_results], model_name=None)
        return context

    @with_retry(_LLM_CALL_RETRY_POLICY)
    async def _generate_llm_response(
        self,
        user_message: str,
        llm,
        kb_results: List[Dict[str, Any]] | None = None,
        chat_id: str | None = None,
    ) -> LLMResponse:
        """Generate LLM response with retry logic. #10732: grounded when kb_results provided."""
        base_system = (
            "You are AutoBot, an advanced autonomous AI assistant. Provide helpful, accurate, and concise responses."
        )
        # #10735: budget KB context via ContextWindowManager (mirrors llm_handler.py ~L793-823)
        kb_context = await self._budget_kb_context(kb_results or [])
        system_prompt = f"{kb_context}\n\n{base_system}" if kb_context else base_system

        # LLMService.chat() takes OpenAI-format dicts (#19649)
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ]

        # Generate response with timeout; chat() records the spend against chat_id
        response = await asyncio.wait_for(
            llm.chat(messages, conversation_id=chat_id),
            timeout=TimingConstants.SHORT_TIMEOUT,
        )
        if response.error:
            raise LLMResponseError(f"LLM chat failed: {response.error}")

        return response


# Global workflow instance manager
class WorkflowManager:
    """Manages workflow instances"""

    def __init__(self):
        """Initialize workflow manager with async lock."""
        self._instance: AsyncChatWorkflow | None = None
        self._lock = asyncio.Lock()

    async def get_workflow(self) -> AsyncChatWorkflow:
        """Get workflow instance"""
        if self._instance is None:
            async with self._lock:
                if self._instance is None:
                    self._instance = AsyncChatWorkflow()

        return self._instance


get_workflow_manager = lazy_singleton(WorkflowManager)


# Convenience function
async def process_chat_message_with_timeout(
    user_message: str, chat_id: str = "default", user_id: str | None = None
) -> ChatWorkflowResult:
    """Process chat message through async workflow"""
    try:
        workflow = await get_workflow_manager().get_workflow()
        result = await asyncio.wait_for(
            workflow.process_chat_message(user_message, chat_id, user_id=user_id), timeout=_CHAT_WORKFLOW_TIMEOUT_S
        )
        return result
    except asyncio.TimeoutError:
        logger.error(
            "Chat workflow timed out after %.0f seconds for message: %s...", _CHAT_WORKFLOW_TIMEOUT_S, user_message[:50]
        )
        # Return emergency fallback response
        return ChatWorkflowResult(
            response=(
                f"I apologize, but I'm experiencing a processing delay. Your message was:"
                f"'{user_message}' (Emergency mode active)"
            ),
            message_type=ChatMessageType.GENERAL_QUERY,
            knowledge_status=KnowledgeStatus.BYPASSED,
            kb_results=[],
            librarian_engaged=False,
            mcp_used=False,
            processing_time=25.0,
        )
    except Exception as e:
        logger.error("Chat workflow error: %s", e)
        return ChatWorkflowResult(
            response=f"I encountered an error processing your message. Error: {str(e)}",
            message_type=ChatMessageType.GENERAL_QUERY,
            knowledge_status=KnowledgeStatus.BYPASSED,
            kb_results=[],
            librarian_engaged=False,
            mcp_used=False,
            processing_time=0.1,
        )
