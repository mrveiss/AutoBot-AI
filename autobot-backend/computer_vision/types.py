# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Computer Vision Types and Data Classes

Issue #381: Extracted from computer_vision_system.py god class refactoring.
Contains core data structures for UI element detection and screen state.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List

import numpy as np

from .collections import UIElementCollection
from .ui_element import UIElement


@dataclass
class ScreenState:
    """Complete screen state analysis

    Enhanced to reduce Feature Envy by delegating analysis to UI elements.
    """

    timestamp: float
    screenshot: np.ndarray
    ui_elements: List[UIElement]
    text_regions: List[Dict[str, Any]]
    dominant_colors: List[Dict[str, Any]]
    layout_structure: Dict[str, Any]
    automation_opportunities: List[Dict[str, Any]]
    context_analysis: Dict[str, Any]
    confidence_score: float
    multimodal_analysis: List[Dict[str, Any]] | None = None  # New field for multi-modal processing results

    def get_element_collection(self) -> UIElementCollection:
        """Get UI elements as a collection with analysis methods"""
        return UIElementCollection(self.ui_elements)

    def count_low_confidence_elements(self, threshold: float = 0.6) -> int:
        """Count elements with low confidence (Feature Envy fix)"""
        return sum(1 for el in self.ui_elements if el.has_low_confidence(threshold))

    def get_low_confidence_elements(self, threshold: float = 0.6) -> List[UIElement]:
        """Get all low-confidence elements (Feature Envy fix)"""
        return [el for el in self.ui_elements if el.has_low_confidence(threshold)]

    def get_automation_readiness(self) -> Dict[str, Any]:
        """Get automation readiness from context (Feature Envy fix)"""
        return self.context_analysis.get("automation_readiness", {})

    def is_automation_ready(self) -> bool:
        """Check if screen is automation ready (Feature Envy fix)"""
        readiness = self.get_automation_readiness()
        return readiness.get("recommendation") == "ready"

    def generate_recommendations(self) -> List[Dict[str, Any]]:
        """Generate actionable recommendations based on analysis"""
        recommendations = []

        # Automation recommendations
        if len(self.automation_opportunities) > 0:
            recommendations.append(
                {
                    "type": "automation",
                    "priority": "high",
                    "description": (f"Found {len(self.automation_opportunities)} automation opportunities"),
                    "actions": ["create_automation_workflow", "test_interactions"],
                }
            )

        # UI improvement recommendations (Feature Envy fix - use delegated method)
        low_confidence_count = self.count_low_confidence_elements()
        if low_confidence_count > 0:
            recommendations.append(
                {
                    "type": "ui_analysis",
                    "priority": "medium",
                    "description": (f"{low_confidence_count} elements have low detection confidence"),
                    "actions": ["improve_detection", "manual_verification"],
                }
            )

        # Context recommendations (Feature Envy fix - use delegated method)
        readiness = self.get_automation_readiness()
        if readiness.get("recommendation") == "needs_improvement":
            recommendations.append(
                {
                    "type": "preparation",
                    "priority": "medium",
                    "description": "Screen may need preparation for automation",
                    "actions": ["optimize_screen_state", "enhance_element_visibility"],
                }
            )

        return recommendations

    def get_analysis_summary(self) -> Dict[str, Any]:
        """Get summary of screen analysis"""
        return {
            "timestamp": self.timestamp,
            "confidence_score": self.confidence_score,
            "elements_detected": len(self.ui_elements),
            "text_regions": len(self.text_regions),
            "automation_opportunities": len(self.automation_opportunities),
        }
