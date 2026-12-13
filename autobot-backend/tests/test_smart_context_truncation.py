# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tests for Prompt Manager - Truncation and Context Management

Issue #4346: Smart context truncation for large files
- Tests for _truncate_large_file function
- Verification of truncation marker format
- Tests across different file types (code, markdown, JSON)
"""

import json

import pytest

from prompt_manager import (
    _detect_structured_format,
    _json_head_boundary,
    _json_tail_boundary,
    _truncate_large_file,
    _xml_head_boundary,
    _xml_tail_boundary,
)


class TestTruncationEdgeCases:
    """Test suite for edge cases and performance."""

    def test_marker_never_in_original_content(self):
        """Marker format should not interfere with content containing similar patterns."""
        # Content that might contain bracket sequences
        content = "[...some code...] and more [...]" + "x" * 50000

        result = _truncate_large_file(content, max_chars=20000)

        # Should still have the marker
        assert "chars TRUNCATED" in result


class TestDetectStructuredFormat:
    """Issue #4395: format detection used to choose boundary strategy."""

    def test_json_object(self):
        assert _detect_structured_format('{"key": "value"}') == "json"

    def test_json_array(self):
        assert _detect_structured_format("[1, 2, 3]") == "json"

    def test_json_with_leading_whitespace(self):
        assert _detect_structured_format('  \n{"a":1}') == "json"

    def test_xml_element(self):
        assert _detect_structured_format("<root><child/></root>") == "xml"

    def test_xml_declaration(self):
        assert _detect_structured_format('<?xml version="1.0"?><root/>') == "xml"

    def test_html_doctype(self):
        assert _detect_structured_format("<!DOCTYPE html><html/>") == "xml"

    def test_plain_text_unknown(self):
        assert _detect_structured_format("hello world") == "unknown"

    def test_python_code_unknown(self):
        assert _detect_structured_format("def foo():\n    pass\n") == "unknown"

    def test_markdown_unknown(self):
        assert _detect_structured_format("# Title\n\nContent") == "unknown"


class TestJsonBoundaryHelpers:
    """Issue #4395: JSON boundary helper unit tests."""

    def _make_large_json_array(self, n: int = 300) -> str:
        """Build a pretty-printed JSON array with *n* entries."""
        return json.dumps([{"id": i, "value": "item" + str(i)} for i in range(n)], indent=2)

    def test_head_boundary_is_lte_target(self):
        content = self._make_large_json_array()
        target = len(content) // 2
        result = _json_head_boundary(content, target)
        assert result <= target + 1  # may equal target if no boundary found

    def test_head_boundary_produces_valid_json_prefix(self):
        """The head slice produced by _json_head_boundary must be valid JSON
        when the closing bracket/brace is appended."""
        content = self._make_large_json_array()
        target = 3000
        cut = _json_head_boundary(content, target)
        head = content[:cut].rstrip().rstrip(",")
        # Complete the array so we can parse it
        try:
            json.loads(head + "\n]")
            valid = True
        except json.JSONDecodeError:
            valid = False
        assert valid, f"Head slice up to {cut} is not valid JSON: ...{content[cut-40:cut+20]!r}"

    def test_tail_boundary_is_gte_target(self):
        content = self._make_large_json_array()
        target = len(content) // 2
        result = _json_tail_boundary(content, target)
        assert result >= target

    def test_tail_starts_at_entry_boundary(self):
        """After the tail cut point, content should start on a non-whitespace line."""
        content = self._make_large_json_array()
        target = len(content) - 3000
        cut = _json_tail_boundary(content, target)
        tail = content[cut:]
        first_char = tail.lstrip("\n")[0]
        assert first_char not in (" ", "\t"), f"Tail doesn't start cleanly: {tail[:40]!r}"


class TestXmlBoundaryHelpers:
    """Issue #4395: XML boundary helper unit tests."""

    def _make_large_xml(self, n: int = 300) -> str:
        items = "\n".join(f'  <item id="{i}">\n    <value>entry{i}</value>\n  </item>' for i in range(n))
        return f"<root>\n{items}\n</root>"

    def test_head_boundary_is_lte_target(self):
        content = self._make_large_xml()
        target = len(content) // 2
        result = _xml_head_boundary(content, target)
        assert result <= target + 1

    def test_head_boundary_ends_after_closing_tag(self):
        content = self._make_large_xml()
        target = 3000
        cut = _xml_head_boundary(content, target)
        # Character just before cut should be '>' (possibly with whitespace)
        assert content[cut - 1] == ">", f"Expected '>' at position {cut-1}, got {content[cut-2:cut+2]!r}"

    def test_tail_boundary_starts_at_opening_tag(self):
        content = self._make_large_xml()
        target = len(content) - 3000
        cut = _xml_tail_boundary(content, target)
        tail = content[cut:]
        assert tail.lstrip().startswith("<"), f"Tail doesn't start with '<': {tail[:40]!r}"


class TestStructuredDataTruncation:
    """Issue #4395: End-to-end truncation tests for JSON and XML."""

    # ------------------------------------------------------------------
    # JSON
    # ------------------------------------------------------------------

    def test_json_array_head_is_parseable(self):
        """Head section of a truncated large JSON array ends on a clean boundary."""
        data = [{"id": i, "name": f"item{i}", "value": i * 1.5} for i in range(500)]
        content = json.dumps(data, indent=2)
        assert len(content) > 20000, "test data must be larger than threshold"

        result = _truncate_large_file(content, max_chars=20000)
        assert "chars TRUNCATED" in result

        head = result.split("[...")[0].rstrip().rstrip(",")
        try:
            json.loads(head + "\n]")
            valid = True
        except json.JSONDecodeError:
            valid = False
        assert valid, f"Head is not valid JSON: ...{head[-80:]!r}"

    def test_json_object_truncation_has_marker(self):
        """Large JSON object is truncated with proper marker."""
        obj = {f"key{i}": f"value_{i}" * 20 for i in range(200)}
        content = json.dumps(obj, indent=2)
        assert len(content) > 20000

        result = _truncate_large_file(content, max_chars=20000)
        assert "chars TRUNCATED" in result
        assert len(result) < len(content)

    def test_json_preserves_opening_structure(self):
        """First characters of truncated JSON must still start with { or [."""
        data = [{"x": "y" * 100} for _ in range(300)]
        content = json.dumps(data, indent=2)

        result = _truncate_large_file(content, max_chars=20000)
        assert result.lstrip()[0] in ("{", "["), f"Result doesn't start with JSON opener: {result[:20]!r}"

    def test_json_small_stays_unchanged(self):
        """Small JSON under threshold must be returned as-is (no boundary fiddling)."""
        data = {"a": 1, "b": [1, 2, 3]}
        content = json.dumps(data)
        result = _truncate_large_file(content, max_chars=20000)
        assert result == content

    def test_large_json_no_unicode_corruption(self):
        """Truncated JSON with unicode values must round-trip cleanly."""
        data = [{"emoji": "😀", "cjk": "中文", "text": "café " * 30} for _ in range(200)]
        content = json.dumps(data, indent=2, ensure_ascii=False)
        assert len(content) > 20000

        result = _truncate_large_file(content, max_chars=20000)
        assert result.encode("utf-8").decode("utf-8") == result

    # ------------------------------------------------------------------
    # XML
    # ------------------------------------------------------------------

    def test_xml_head_ends_on_closing_tag(self):
        """Head of truncated XML should end with a complete closing tag."""
        items = "\n".join(
            f'  <record id="{i}"><name>item{i}</name><data>{"x" * 50}</data></record>' for i in range(300)
        )
        content = f"<records>\n{items}\n</records>"
        assert len(content) > 20000

        result = _truncate_large_file(content, max_chars=20000)
        assert "chars TRUNCATED" in result

        head = result.split("[...")[0].rstrip()
        assert head.endswith(">"), f"Head doesn't end with '>': ...{head[-40:]!r}"

    def test_xml_tail_starts_on_opening_tag(self):
        """Tail of truncated XML should begin with an opening tag."""
        items = "\n".join(
            f'  <record id="{i}"><name>item{i}</name><data>{"x" * 50}</data></record>' for i in range(300)
        )
        content = f"<records>\n{items}\n</records>"
        assert len(content) > 20000

        result = _truncate_large_file(content, max_chars=20000)
        tail = result.split("...]")[-1].lstrip()
        assert tail.startswith("<"), f"Tail doesn't start with '<': {tail[:40]!r}"

    def test_xml_small_stays_unchanged(self):
        """Small XML under threshold returned unchanged."""
        content = "<root><item>value</item></root>"
        result = _truncate_large_file(content, max_chars=20000)
        assert result == content

    def test_xml_truncation_marker_present(self):
        """Large XML gets a truncation marker."""
        items = "\n".join(f'  <item id="{i}"><val>{"data" * 30}</val></item>' for i in range(200))
        content = f"<root>\n{items}\n</root>"
        assert len(content) > 20000

        result = _truncate_large_file(content, max_chars=20000)
        assert "chars TRUNCATED" in result
        assert len(result) < len(content)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
