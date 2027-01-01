# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24403: the drive connectors take the text out of a document outside the event loop."""

from __future__ import annotations

import asyncio
import threading
from unittest.mock import AsyncMock

import pytest

from knowledge.connectors.gdrive import GoogleDriveConnector
from knowledge.connectors.models import ConnectorConfig
from knowledge.connectors.onedrive import OneDriveConnector

#: Only how long a broken connector is waited for before the test fails.
_GIVE_UP_S = 5


def _config(kind: str) -> ConnectorConfig:
    return ConnectorConfig(connector_id="c1", connector_type=kind, name="n", config={"token": "t"})


def _gdrive(file_ext: str):
    connector = GoogleDriveConnector(_config("gdrive"))
    connector._drive_request = AsyncMock(return_value={"status_code": 200, "content": b"x"})
    return lambda: connector._file_text("f1", "a" + file_ext, file_ext)


def _onedrive(file_ext: str):
    connector = OneDriveConnector(_config("onedrive"))
    connector._graph_request = AsyncMock(return_value={"status_code": 200, "content": b"x"})
    return lambda: connector._file_text("u", "f1", "a" + file_ext, file_ext)


@pytest.mark.parametrize(
    "module, made, file_ext, extractor",
    [
        ("gdrive", _gdrive, ".docx", "_extract_text_from_docx"),
        ("gdrive", _gdrive, ".pdf", "_extract_pdf_document"),
        ("onedrive", _onedrive, ".docx", "_extract_text_from_docx"),
        ("onedrive", _onedrive, ".pdf", "_extract_pdf_document"),
        ("onedrive", _onedrive, ".xlsx", "_extract_text_from_xlsx"),
        ("onedrive", _onedrive, ".pptx", "_extract_text_from_pptx"),
    ],
)
async def test_the_loop_runs_while_a_document_is_read(monkeypatch, module, made, file_ext, extractor) -> None:
    """The extraction asks the loop to act and waits for it: a loop that the extraction holds never does."""
    loop, acted, seen = asyncio.get_running_loop(), threading.Event(), []

    def _extract(_content_bytes: bytes):
        loop.call_soon_threadsafe(acted.set)
        seen.append(acted.wait(_GIVE_UP_S))
        return None if extractor == "_extract_pdf_document" else "text"

    monkeypatch.setattr("knowledge.connectors.%s.%s" % (module, extractor), _extract)

    await made(file_ext)()

    assert seen == [True]
