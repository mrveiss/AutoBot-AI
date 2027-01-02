# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The content check for a connector whose sources are web pages (#23753)."""

from dataclasses import replace

from knowledge.connectors.models import ContentResult, SourceLeftOut
from web_fetch.ingest import storable_page_text


class CheckedPageText:
    """Listed before ``AbstractConnector``: a page is stored only in the form the content check allows."""

    async def _ingest_content(self, content: ContentResult) -> str | None:
        if content.content.strip():
            url, title = content.metadata.get("url", ""), content.metadata.get("title", "")
            text = await storable_page_text(content.content, url, title)
            if text is None:
                raise SourceLeftOut("the content check refused this page")
            content = replace(content, content=text)
        return await super()._ingest_content(content)  # type: ignore[misc]  # the connector base
