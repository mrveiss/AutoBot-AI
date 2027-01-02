# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The multi-machine dashboard takes its machines from Prometheus (#24628)."""

import json
import re
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO / "tools" / "lint"))

from check_fleet_addressing_uncovered import private_address_lines  # noqa: E402

_DASHBOARDS = _REPO / "autobot-infrastructure/shared/config/grafana/dashboards"
# A selector body may hold ``${variable}``; the file is JSON, so a quote inside it is escaped.
_SERVICE_SELECTOR = re.compile(r"autobot_service_\w+\{((?:\$\{[^}]*\}|[^{}])*)\}")
_FILE = _DASHBOARDS / "autobot-multi-machine.json"


@pytest.fixture(scope="module")
def dashboard() -> dict:
    return json.loads(_FILE.read_text(encoding="utf-8"))


def _under_the_row(dashboard: dict) -> list[dict]:
    panels = dashboard["panels"]
    (start,) = [i for i, panel in enumerate(panels) if panel["type"] == "row"]
    return panels[start + 1 :]


def test_one_row_repeats_per_machine(dashboard) -> None:
    (row,) = [panel for panel in dashboard["panels"] if panel["type"] == "row"]
    assert (row["repeat"], row["collapsed"], row["panels"]) == ("machine", False, [])
    assert all(panel["gridPos"]["y"] > row["gridPos"]["y"] for panel in _under_the_row(dashboard))


def test_the_variable_asks_the_node_job_what_is_measured_now(dashboard) -> None:
    (variable,) = dashboard["templating"]["list"]
    assert (variable["name"], variable["type"]) == ("machine", "query")
    assert (variable["multi"], variable["includeAll"], variable["refresh"]) == (True, True, 2)
    assert variable["query"]["query"].startswith("query_result(")
    assert 'up{job="node"}' in variable["query"]["query"]


def test_the_variables_regex_reads_the_instance_and_the_name(dashboard) -> None:
    (variable,) = dashboard["templating"]["list"]
    pattern = variable["regex"].strip("/").replace("(?<", "(?P<")
    series = '{instance="m:9100", node_name="a "b"", node_title="a "b" (redis)"} 1 0'
    found = re.search(pattern, series)
    assert found is not None
    assert found.group("value", "text") == ("m:9100", 'a "b" (redis)')


def test_every_panel_under_the_row_selects_the_repeated_machine(dashboard) -> None:
    panels = _under_the_row(dashboard)
    assert len(panels) == 5
    for panel in panels:
        for target in panel["targets"]:
            metrics = re.findall(r"\b(?:node_\w+|up)\{", target["expr"])
            assert metrics, panel["title"]
            assert target["expr"].count('instance="${machine:raw}"') == len(metrics), panel["title"]


def test_the_file_names_no_machine(dashboard) -> None:
    assert private_address_lines(_FILE.read_text(encoding="utf-8")) == []


def test_the_datasource_is_the_one_the_other_dashboards_use(dashboard) -> None:
    neighbour = json.loads((_DASHBOARDS / "autobot-system.json").read_text(encoding="utf-8"))
    expected = neighbour["panels"][0]["datasource"]
    (variable,) = dashboard["templating"]["list"]
    assert all(panel["datasource"] == expected for panel in [*dashboard["panels"], variable])
    assert (dashboard["uid"], dashboard["title"]) == ("autobot-multi-machine", "AutoBot Multi-Machine Infrastructure")


def _wrong_service_selectors(text: str) -> list[str]:
    """Selectors of an ``autobot_service_*`` metric by ``service``; the label is ``service_name``."""
    return [body for body in _SERVICE_SELECTOR.findall(text) if re.search(r"\bservice\s*(?:=|!=|!~)", body)]


def test_no_dashboard_selects_a_label_the_service_metrics_do_not_have() -> None:
    files = sorted(_REPO.glob("autobot-infrastructure/shared/config/grafana/dashboards/*.json"))
    assert len(files) >= 10, f"only {len(files)} dashboards read"
    assert not [path.name for path in files if _wrong_service_selectors(path.read_text(encoding="utf-8"))]


@pytest.mark.parametrize("operator", ["=", "!=", "=~", "!~"])
@pytest.mark.parametrize("value", ["redis", "${service:raw}"])
def test_the_label_detector_tells_service_from_service_name(operator: str, value: str) -> None:
    template = json.dumps({"expr": 'autobot_service_status{host="a", LABEL%s"%s"}' % (operator, value)})
    assert len(_wrong_service_selectors(template.replace("LABEL", "service"))) == 1
    assert _wrong_service_selectors(template.replace("LABEL", "service_name")) == []


def test_the_api_health_dashboard_reads_the_backends_status() -> None:
    assert 'up{job=\\"autobot-backend\\"}' in (_DASHBOARDS / "autobot-api-health.json").read_text(encoding="utf-8")
