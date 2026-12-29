# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
RoutingStrategy Protocol — pluggable interface for LLM routing strategies.

Issue #6595: Cost-aware and latency-aware routing strategies.

New strategies implement this Protocol and register themselves in registry.py.
Adding a strategy = one new file; no edits to existing routers required.
"""

from typing import Dict, List, Protocol, Tuple, runtime_checkable

from .tier_config import ComplexityResult


def complexity_candidates(models, complexity: ComplexityResult) -> List[str]:
    """Models eligible given the complexity floor, shared by the cost and latency routers.

    GH#9050 added a "trivial" tier below "simple"; requests scoring below the
    simple floor must remain eligible for the cheap model (issue #11834).
    """
    if complexity.is_trivial or complexity.is_simple:
        return [models.simple, models.complex]
    return [models.complex]


@runtime_checkable
class RoutingStrategy(Protocol):
    """
    Protocol that every routing strategy must satisfy.

    ``route()`` must be synchronous so it can be called from both sync and
    async paths without awaiting.  Strategies that need Redis do their I/O
    in a separate async refresh task (see LatencyRouter).
    """

    def route(
        self,
        messages: List[Dict],
        requested_model: str | None = None,
    ) -> Tuple[str, ComplexityResult]:
        """
        Select a model for the given request.

        Args:
            messages: Conversation messages to analyse.
            requested_model: Model originally requested by the caller.

        Returns:
            (selected_model, result) where result carries score/reasoning.
        """
        ...

    def get_metrics(self) -> Dict:
        """Return a dict of strategy-specific metrics for monitoring."""
        ...

    def reset_metrics(self) -> None:
        """Zero the strategy's metrics (admin reset, #696)."""
        ...


__all__ = ["RoutingStrategy", "complexity_candidates"]
