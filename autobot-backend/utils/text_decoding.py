# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How the base reads the text-like file types: HTML sanitised, JSON re-serialised, the rest as UTF-8.

Moved from ``api.knowledge`` (#23845) so that code below the API layer can use the same rules.
"""

from __future__ import annotations

import json


def _fallback_html_strip(html_content: str) -> tuple:
    """
    Fallback HTML stripping using HTMLParser when _HtmlTextExtractor fails.

    Uses the same _in_script/_in_style suppression pattern as
    _HtmlTextExtractor so script/style content never leaks into output.
    Avoids bare ``<[^>]+>`` regex (CodeQL py/bad-tag-filter).

    Issue #3214.

    Args:
        html_content: Raw HTML content

    Returns:
        Tuple of (plain_text, empty_title)
    """
    import re
    from html import unescape
    from html.parser import HTMLParser

    class _TagStripper(HTMLParser):
        def __init__(self):
            super().__init__()
            self._parts: list[str] = []
            self._in_script = False
            self._in_style = False

        def handle_starttag(self, tag, attrs):
            tag_lower = tag.lower()
            if tag_lower == "script":
                self._in_script = True
            elif tag_lower == "style":
                self._in_style = True

        def handle_endtag(self, tag):
            tag_lower = tag.lower()
            if tag_lower == "script":
                self._in_script = False
            elif tag_lower == "style":
                self._in_style = False

        def handle_data(self, data: str):
            if not self._in_script and not self._in_style:
                self._parts.append(data)

        def get_text(self) -> str:
            return " ".join(self._parts)

    stripper = _TagStripper()
    stripper.feed(html_content)
    text = unescape(stripper.get_text())
    return re.sub(r"\s+", " ", text).strip(), ""


class _HtmlTextExtractor:
    """
    HTML parser that extracts text content and title.

    Skips script and style tag content for safe text extraction.
    Issue #620.
    """

    def __init__(self):
        from html.parser import HTMLParser

        self._parser = HTMLParser()
        self._parser.handle_starttag = self._handle_starttag
        self._parser.handle_endtag = self._handle_endtag
        self._parser.handle_data = self._handle_data
        self.text_parts = []
        self.title = ""
        self._in_script = False
        self._in_style = False
        self._in_title = False

    def _handle_starttag(self, tag, attrs):
        tag_lower = tag.lower()
        if tag_lower == "script":
            self._in_script = True
        elif tag_lower == "style":
            self._in_style = True
        elif tag_lower == "title":
            self._in_title = True

    def _handle_endtag(self, tag):
        tag_lower = tag.lower()
        if tag_lower == "script":
            self._in_script = False
        elif tag_lower == "style":
            self._in_style = False
        elif tag_lower == "title":
            self._in_title = False

    def _handle_data(self, data):
        if self._in_title:
            self.title = data.strip()
        elif not self._in_script and not self._in_style:
            text = data.strip()
            if text:
                self.text_parts.append(text)

    def feed(self, html_content: str):
        """Feed HTML content to the parser. Issue #620."""
        self._parser.feed(html_content)


def sanitize_html_content(html_content: str) -> tuple:
    """
    Safely extract text and title from HTML content.

    Uses html.parser for safe HTML processing instead of regex.
    Issue #549 Code Review: Security fix.

    Args:
        html_content: Raw HTML content

    Returns:
        Tuple of (plain_text, extracted_title)
    """
    extractor = _HtmlTextExtractor()
    try:
        extractor.feed(html_content)
    except Exception:
        return _fallback_html_strip(html_content)

    plain_text = " ".join(extractor.text_parts)
    return plain_text, extractor.title


def decode_by_category(raw: bytes, category: str) -> str:
    """The text of a type whose category the base decodes: ``markup``, ``data`` or ``text``."""
    text = raw.decode("utf-8", errors="replace")
    if category == "markup":
        return sanitize_html_content(text)[0]
    if category == "data":
        try:
            return json.dumps(json.loads(text), indent=2)
        except json.JSONDecodeError:
            return text
    return text
