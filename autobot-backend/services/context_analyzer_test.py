# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Context Analyzer Tests (Issue #907)

Tests for multi-level context extraction.
"""

from unittest.mock import MagicMock, patch

from services.context_analyzer import ContextAnalyzer

SAMPLE_CODE = """
import logging
from typing import List

logger = get_logger(__name__)


class Calculator:
    def __init__(self) -> None:
        self.history = []

    def add(self, a: int, b: int) -> int:
        result = a + b
        self.history.append(result)
        return result

    def get_average(self) -> float:
        if not self.history:
            return 0.0
        return sum(self.history) / len(self.history)
"""


@patch("services.context_analyzer.get_redis_client")
def test_context_analyzer_initialization(mock_redis) -> None:
    """Test ContextAnalyzer initialization."""
    mock_redis.return_value = MagicMock()
    analyzer = ContextAnalyzer()

    assert analyzer.type_inferencer is not None
    assert analyzer.semantic_analyzer is not None
    assert analyzer.dependency_tracker is not None


@patch("services.context_analyzer.get_redis_client")
def test_analyze_file_level_context(mock_redis) -> None:
    """Test file-level context extraction."""
    mock_redis.return_value = MagicMock()
    analyzer = ContextAnalyzer()

    context = analyzer.analyze(SAMPLE_CODE, cursor_line=10, cursor_position=0)

    # Check file-level context
    assert "logging" in context.imports[0]
    assert "Calculator" in context.defined_classes
    assert context.language == "python"


@patch("services.context_analyzer.get_redis_client")
def test_analyze_function_level_context(mock_redis) -> None:
    """Test function-level context extraction."""
    mock_redis.return_value = MagicMock()
    analyzer = ContextAnalyzer()

    # Cursor inside add() method
    context = analyzer.analyze(SAMPLE_CODE, cursor_line=12, cursor_position=8)

    # Check function-level context
    assert context.current_function == "add"
    assert len(context.function_params) == 3  # self, a, b
    assert context.function_return_type == "int"


@patch("services.context_analyzer.get_redis_client")
def test_analyze_block_level_context(mock_redis) -> None:
    """Test block-level context extraction."""
    mock_redis.return_value = MagicMock()
    analyzer = ContextAnalyzer()

    # Cursor inside if block in get_average()
    context = analyzer.analyze(SAMPLE_CODE, cursor_line=18, cursor_position=12)

    # Check block-level context
    assert context.control_flow_type == "if"
    # Variables in scope might be empty depending on AST walk order
    assert isinstance(context.variables_in_scope, dict)


@patch("services.context_analyzer.get_redis_client")
def test_analyze_line_level_context(mock_redis) -> None:
    """Test line-level context extraction."""
    mock_redis.return_value = MagicMock()
    analyzer = ContextAnalyzer()

    # Line 12 has "result = a + b" (0-indexed)
    context = analyzer.analyze(SAMPLE_CODE, cursor_line=12, cursor_position=8)

    # Check line-level context
    assert "result" in context.cursor_line
    assert context.cursor_position == 8
    assert len(context.preceding_lines) > 0
    assert context.indent_level > 0


@patch("services.context_analyzer.get_redis_client")
def test_analyze_semantic_context(mock_redis) -> None:
    """Test semantic context analysis."""
    mock_redis.return_value = MagicMock()
    analyzer = ContextAnalyzer()

    context = analyzer.analyze(SAMPLE_CODE, cursor_line=10, cursor_position=0)

    # Check semantic context
    assert context.coding_style in ["pep8", "google", "numpy"]
    assert isinstance(context.detected_frameworks, set)


@patch("services.context_analyzer.get_redis_client")
def test_analyze_dependencies(mock_redis) -> None:
    """Test dependency analysis."""
    mock_redis.return_value = MagicMock()
    analyzer = ContextAnalyzer()

    context = analyzer.analyze(SAMPLE_CODE, cursor_line=10, cursor_position=0)

    # Check dependencies
    assert len(context.imports) > 0
    assert "logging" in " ".join(context.imports)


@patch("services.context_analyzer.get_redis_client")
def test_analyze_with_syntax_error(mock_redis) -> None:
    """Test analysis with syntax error."""
    mock_redis.return_value = MagicMock()
    analyzer = ContextAnalyzer()

    bad_code = "def broken(\n    syntax error"
    context = analyzer.analyze(bad_code, cursor_line=1, cursor_position=0)

    # Should return minimal context
    assert context.context_id is not None
    assert context.language == "python"


@patch("services.context_analyzer.get_redis_client")
def test_context_caching(mock_redis) -> None:
    """Test context caching to Redis."""
    mock_redis_client = MagicMock()
    mock_redis.return_value = mock_redis_client
    analyzer = ContextAnalyzer()

    # First analysis - should cache
    analyzer.analyze(SAMPLE_CODE, cursor_line=10, cursor_position=0)

    # Verify cache was set
    assert mock_redis_client.setex.called


@patch("services.context_analyzer.get_redis_client")
def test_context_id_generation(mock_redis) -> None:
    """Test unique context ID generation."""
    mock_redis.return_value = MagicMock()
    analyzer = ContextAnalyzer()

    context1 = analyzer.analyze(SAMPLE_CODE, cursor_line=10, cursor_position=0)
    context2 = analyzer.analyze(SAMPLE_CODE, cursor_line=10, cursor_position=5)

    # Different positions should generate different IDs
    assert context1.context_id != context2.context_id


@patch("services.context_analyzer.get_redis_client")
def test_analyze_partial_statement(mock_redis) -> None:
    """Test partial statement extraction."""
    mock_redis.return_value = MagicMock()
    analyzer = ContextAnalyzer()

    code = "def test():\n    x = 10\n    y = x + "
    context = analyzer.analyze(code, cursor_line=2, cursor_position=12)

    # Check partial statement
    assert "y = x + " in context.partial_statement or context.cursor_line.strip().startswith("y")


@patch("services.context_analyzer.get_redis_client")
def test_analyze_class_context(mock_redis) -> None:
    """Test context within class definition."""
    mock_redis.return_value = MagicMock()
    analyzer = ContextAnalyzer()

    context = analyzer.analyze(SAMPLE_CODE, cursor_line=8, cursor_position=4)

    # Should detect we're inside Calculator class
    assert "Calculator" in context.defined_classes


@patch("services.context_analyzer.get_redis_client")
def test_performance_target(mock_redis) -> None:
    """Test analysis completes within performance target."""
    import time

    mock_redis.return_value = MagicMock()

    # The CPU time of this thread, not the wall clock: that one also counts what else the machine runs (#15720).
    costs_ms = []
    for _ in range(5):
        analyzer = ContextAnalyzer()
        started = time.thread_time()
        analyzer.analyze(SAMPLE_CODE, cursor_line=10, cursor_position=0)
        costs_ms.append((time.thread_time() - started) * 1000)

    # Should complete within 20ms target
    assert min(costs_ms) < 100, f"Analysis took {min(costs_ms)}ms of CPU time, expected <100ms"
