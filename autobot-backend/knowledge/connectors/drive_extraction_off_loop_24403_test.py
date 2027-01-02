# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24403: the drive connectors take the text out of a document outside the event loop."""

from __future__ import annotations

import asyncio
import re
import threading
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from knowledge.connectors.confluence import ConfluenceConnector
from knowledge.connectors.gdrive import GoogleDriveConnector
from knowledge.connectors.jira import JiraConnector
from knowledge.connectors.models import ConnectorConfig
from knowledge.connectors.onedrive import OneDriveConnector
from knowledge.connectors.slack import SlackConnector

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


# ===== #24393: the setup guide of the connectors names settings, and each is the one the connector reads =====


_GUIDE = Path(__file__).resolve().parents[3] / "docs/knowledge-base/enterprise-connectors-setup.md"
_MADE = {"Slack": SlackConnector, "Confluence": ConfluenceConnector, "Jira": JiraConnector}
#: A value the connector's own default never is, in the form the setting takes.
_VALUES = {"page_size": 7, "sync_threads": False, "channel_ids": ["c"], "space_keys": ["s"], "project_keys": ["p"]}


def _rows(vendor: str) -> list[tuple[str, str]]:
    """``(config key, attribute that holds it)`` of each row of the vendor's table."""
    table = _GUIDE.read_text(encoding="utf-8").split("### %s config keys" % vendor)[1].split("\n\n")[1]
    rows = [line.split("|") for line in table.split("\n")[2:]]
    return [(cells[1].strip(" `"), cells[4].strip(" `").split(".")[1]) for cells in rows]


def test_the_guide_names_no_source_line() -> None:
    assert not re.findall(r"\.py:\d|`:\d", _GUIDE.read_text(encoding="utf-8"))


@pytest.mark.parametrize("vendor", sorted(_MADE))
def test_each_setting_of_the_table_is_read_into_what_it_names(vendor) -> None:
    rows = _rows(vendor)
    given = {key: _VALUES.get(key, "set-%s" % key) for key, _attribute in rows}

    connector = _MADE[vendor](ConnectorConfig(connector_id="c1", connector_type="t", name="n", config=given))

    assert rows
    assert {key: getattr(connector, attribute) for key, attribute in rows} == given
