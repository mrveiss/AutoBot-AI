# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Context-Aware Decision System

Main entry point for the context-aware decision making system.
Coordinates context collection and decision making.

Part of Issue #381 - God Class Refactoring
"""

import json
from datetime import datetime, timezone
from typing import Any, Dict, List

import numpy as np

from autobot_shared.logging_manager import get_logger
from memory import TaskPriority  # canonical enum (#10626)
from memory import MemoryManager
from task_execution_tracker import get_task_tracker

from .collectors import ContextCollector
from .decision_engine import DecisionEngine
from .models import Decision, DecisionContext
from .time_provider import TimeProvider
from .types import DecisionType

logger = get_logger(__name__)


def _decision_record(decision: Decision) -> Dict[str, Any]:
    """*decision* as the task store can write it (#24657): enums by value, the time as ISO text."""
    data = decision.to_dict()
    data["timestamp"] = datetime.fromtimestamp(decision.timestamp, tz=timezone.utc).isoformat()
    data["confidence"] = float(decision.confidence)  # a number even when a detector handed in its own type
    return json.loads(json.dumps(data, default=str))  # actions are built from collected context


class ContextAwareDecisionSystem:
    """Main context-aware decision making system."""

    def __init__(self, memory_manager: MemoryManager | None = None):
        """Initialize decision system with memory manager, collector, and engine."""
        self.memory_manager = memory_manager or MemoryManager()
        self.context_collector = ContextCollector()
        self.decision_engine = DecisionEngine()
        self.time_provider = TimeProvider()

        # Decision history
        self.decision_history: List[Decision] = []
        self.max_history = 50

        logger.info("Context-Aware Decision System initialized")

    async def make_contextual_decision(self, decision_type: DecisionType, primary_goal: str) -> Decision:
        """Make a decision considering comprehensive context."""

        async with get_task_tracker().track_task(
            "Contextual Decision Making",
            f"Making contextual {decision_type.value} decision: {primary_goal}",
            agent_type="context_aware_decision_system",
            priority=TaskPriority.HIGH,
            inputs={"decision_type": decision_type.value, "primary_goal": primary_goal},
        ) as task_context:
            try:
                # Collect comprehensive context
                decision_context = await self.context_collector.collect_comprehensive_context(
                    decision_type, primary_goal
                )

                # Make decision based on context
                decision = await self.decision_engine.make_decision(decision_context)

                # Update decision history
                self._update_history(decision)

                # Store in memory system
                await self._store_decision_in_memory(decision, decision_context)

                task_context.set_outputs(
                    {
                        "decision_id": decision.decision_id,
                        "chosen_action": decision.chosen_action.get("action", "unknown"),
                        "confidence": decision.confidence,
                        "requires_approval": decision.requires_approval,
                    }
                )

                logger.info(
                    f"Contextual decision made: {decision.chosen_action.get('action')} "
                    f"(confidence: {decision.confidence:.2f})"
                )
                return decision

            except Exception as e:
                task_context.set_outputs({"error": "Contextual decision making failed"})
                logger.error("Contextual decision making failed: %s", e)
                raise

    def _update_history(self, decision: Decision) -> None:
        """Update decision history with new decision."""
        self.decision_history.append(decision)
        if len(self.decision_history) > self.max_history:
            self.decision_history = self.decision_history[-self.max_history :]

    async def _create_decision_record(self, decision: Decision, context: DecisionContext, data: Dict) -> str:
        """Open the task record that holds *data*, the storable form of *decision*."""
        return await self.memory_manager.acreate_task_record(
            task_name=f"Decision: {decision.decision_type.value}",
            description=(f"Contextual decision making: " f"{decision.chosen_action.get('action', 'unknown')}"),
            priority=TaskPriority.MEDIUM,
            agent_type="context_aware_decision_system",
            inputs={
                "decision_type": decision.decision_type.value,
                "primary_goal": context.primary_goal,
                "context_elements_count": len(context.context_elements),
            },
            metadata={
                "decision_data": data,
                "context_summary": {
                    "elements_count": len(context.context_elements),
                    "constraints_count": len(context.constraints),
                    "actions_count": len(context.available_actions),
                    "risk_factors_count": len(context.risk_factors),
                },
            },
        )

    async def _record_decision_in_memory(self, decision: Decision, context: DecisionContext) -> None:
        """Create, start, and complete the decision's task record.

        Issue #12101: extracted so ``_store_decision_in_memory`` records the
        create->start->complete sequence off the event loop.
        Issue #12185: uses the MemoryManager async task-write variants, which own
        the sync-SQLite offload internally (no inline asyncio.to_thread needed).
        """
        data = _decision_record(decision)
        task_id = await self._create_decision_record(decision, context, data)
        await self.memory_manager.astart_task(task_id)
        await self.memory_manager.acomplete_task(
            task_id,
            outputs={key: data[key] for key in ("chosen_action", "confidence", "requires_approval")},
        )

    async def _store_decision_in_memory(self, decision: Decision, context: DecisionContext) -> None:
        """Store decision and context in enhanced memory system.

        Issue #12185: the create->start->complete sequence uses the MemoryManager
        async task-write variants, which own the sync-SQLite offload.
        """
        try:
            await self._record_decision_in_memory(decision, context)
        except Exception as e:
            logger.error("Failed to store decision in memory: %s", e)

    def get_decision_history(self, limit: int | None = None) -> List[Dict[str, Any]]:
        """Get recent decision history."""
        history = self.decision_history
        if limit:
            history = history[-limit:]

        return [decision.get_summary() for decision in history]

    def get_system_status(self) -> Dict[str, Any]:
        """Get decision system status."""
        recent_decisions = self.decision_history[-10:] if self.decision_history else []

        return {
            "total_decisions": len(self.decision_history),
            "recent_decisions_count": len(recent_decisions),
            "average_confidence": (
                float(np.mean([d.confidence for d in recent_decisions])) if recent_decisions else 0.0
            ),
            "approval_required_rate": (
                float(np.mean([d.requires_approval for d in recent_decisions])) if recent_decisions else 0.0
            ),
            "most_common_decision_type": (
                max(
                    [d.decision_type for d in recent_decisions],
                    key=[d.decision_type for d in recent_decisions].count,
                ).value
                if recent_decisions
                else "none"
            ),
            "context_collection_status": "active",
            "decision_engine_status": "active",
        }

    def clear_history(self) -> None:
        """Clear decision history."""
        self.decision_history.clear()

    def get_context_cache(self) -> List[Dict[str, Any]]:
        """Get current context cache."""
        return [ce.to_dict() for ce in self.context_collector.get_cached_context()]
