# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24393: the setup guide of the connectors names settings, and each is the one the connector reads."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from knowledge.connectors.confluence import ConfluenceConnector
from knowledge.connectors.jira import JiraConnector
from knowledge.connectors.models import ConnectorConfig
from knowledge.connectors.slack import SlackConnector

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
