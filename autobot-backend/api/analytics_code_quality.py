# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Pure scoring helpers behind the analytics code-quality routes (#22198).

Split out of ``analytics_code`` to keep that module under the file-size ceiling.
"""

MAINTAINABILITY_SCORES = {"excellent": 95, "good": 80, "fair": 65, "poor": 40}


def apply_analysis_to_assessment(quality_assessment: dict, code_data: dict) -> None:
    """Overwrite the default assessment scores with the cached analysis' figures."""
    complexity = code_data.get("complexity", 5)
    quality_assessment["complexity"] = max(0, (10 - complexity) * 10)

    quality_assessment["testability"] = code_data.get("test_coverage", 70)
    quality_assessment["documentation"] = code_data.get("doc_coverage", 65)

    maintainability = code_data.get("maintainability", "good")
    quality_assessment["maintainability"] = MAINTAINABILITY_SCORES.get(maintainability, 80)

    # Overall score is average of all factors
    quality_assessment["overall_score"] = round(
        (
            quality_assessment["maintainability"]
            + quality_assessment["testability"]
            + quality_assessment["documentation"]
            + quality_assessment["complexity"]
            + quality_assessment["security"]
            + quality_assessment["performance"]
        )
        / 6,
        1,
    )


def quality_recommendations(code_data: dict) -> list:
    """Recommendations derived from the cached analysis' complexity and coverage."""
    recommendations = []
    if code_data.get("complexity", 0) > 7:
        recommendations.append(
            {
                "type": "complexity",
                "message": ("High complexity detected. Consider refactoring complex functions."),
                "priority": "medium",
            }
        )

    if code_data.get("test_coverage", 0) < 70:
        recommendations.append(
            {
                "type": "testing",
                "message": "Low test coverage. Consider adding more unit tests.",
                "priority": "high",
            }
        )
    return recommendations


def security_problem_filter(source_id: str) -> dict:
    """ChromaDB filter for ONE source's security-type problems (#22198)."""
    return {
        "$and": [
            {"type": "problem"},
            {"source_id": source_id},
            {"problem_type": {"$in": ["security", "hardcode", "vulnerability"]}},
        ]
    }
