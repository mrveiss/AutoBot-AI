# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every line of an application log that can have a time has one, and says when it is another line's.

Only a line that opens with its time had one. The task queue's workers open theirs with a bracket, and a
traceback or a web server's line has none at all: the page showed no time for any of them, and the filter for
the last hours let all of them through, however old they were. All lines here are made up.
"""

from __future__ import annotations

import secrets
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _real_auth_import import load_real_auth  # noqa: E402
from _real_orm_import import import_modules_with_real_orm  # noqa: E402


async def _no_db():  # never called: no route runs here
    yield None


_fake_db = types.ModuleType("services.database")
_fake_db.get_db = _no_db
_fake_db.db_service = None

_auth = load_real_auth(secrets.token_hex(32))
with patch.dict(sys.modules, {"services.auth": _auth, "services.database": _fake_db}):
    (_api,) = import_modules_with_real_orm(import_names=("api.app_logs",))

_AT_TEN = datetime(2026, 7, 23, 10, 0, tzinfo=timezone.utc)
_NODE = MagicMock(node_id="node-1", ip_address="node.example.test")


@pytest.fixture
def on_node(monkeypatch):
    """Sets what a command answers on the node; the last set answer of a program counts."""
    answers: dict[str, tuple[int, str, str]] = {}

    async def run(_node, tokens):
        return answers.get(tokens[0], (127, "", "not found"))

    monkeypatch.setattr(_api, "_run_on_node", run)
    return answers


@pytest.mark.parametrize(
    ("raw", "severity"),
    [
        ("[2026-07-23 10:00:00,000: INFO/MainProcess] a task was received", "INFO"),
        ("[2026-07-23 10:00:00,000: WARNING/ForkPoolWorker-1] a task was slow", "WARNING"),
        ("2026-07-23 10:00:00,000 - worker - ERROR - a task failed", "ERROR"),
    ],
)
def test_a_time_is_read_with_and_without_a_bracket_before_it(raw, severity):
    entry = _api._parse_app_log_line(raw, 1)
    assert (entry.timestamp, entry.severity, entry.timestamp_inherited) == (_AT_TEN, severity, False)


def test_a_time_further_on_in_a_line_is_not_the_time_of_the_line():
    assert _api._parse_app_log_line("next run at 2026-07-23 10:00:00", 1).timestamp is None


def test_a_line_without_a_time_takes_the_one_before_and_says_so():
    entries = _api._build_app_log_entries(
        [
            "INFO:     a line whose predecessor was not read",
            "2026-07-23 10:00:00,000 - worker - ERROR - boom",
            "Traceback (most recent call last):",
            "ValueError: made up",
            "[2026-07-23 10:05:00,000: INFO/MainProcess] goes on",
            "INFO:     a request was served",
        ]
    )
    later = _AT_TEN + timedelta(minutes=5)
    assert [(entry.line_number, entry.timestamp, entry.timestamp_inherited) for entry in entries] == [
        (6, later, True),
        (5, later, False),
        (4, _AT_TEN, True),
        (3, _AT_TEN, True),
        (2, _AT_TEN, False),
        (1, None, False),
    ]


def test_an_old_traceback_is_filtered_out_with_its_line():
    now = datetime.now(timezone.utc)
    lines = ["2020-01-01 10:00:00 ERROR long ago", "ValueError: made up", f"{now:%Y-%m-%d %H:%M:%S} INFO now"]
    kept = _api._filter_app_log_entries(
        _api._build_app_log_entries(lines), severity=None, q=None, cutoff=now - timedelta(hours=1)
    )
    assert [entry.line_number for entry in kept] == [3]


@pytest.mark.parametrize(
    ("answer", "hours"),
    [((0, "+0200\n", ""), 2), ((0, "-0500\n", ""), -5), ((0, "no offset", ""), 0), ((127, "", "not found"), 0)],
)
async def test_without_a_name_the_zone_is_the_offset_the_node_gives_else_utc(on_node, answer, hours):
    on_node["date"] = answer
    assert (await _api._node_time_zone(_NODE)).utcoffset(None) == timedelta(hours=hours)


async def test_a_line_from_before_a_clock_change_has_the_offset_of_its_own_day(on_node):
    """Read in summer with the offset of that day alone, every winter line was an hour off."""
    on_node["readlink"] = (0, "/usr/share/zoneinfo/Europe/Riga\n", "")
    on_node["date"] = (0, "+0300\n", "")
    zone = await _api._node_time_zone(_NODE)
    lines = ["2026-01-10 12:00:00 INFO in winter", "2026-07-10 12:00:00 INFO in summer"]
    assert [entry.timestamp for entry in _api._build_app_log_entries(lines, zone)] == [
        datetime(2026, 7, 10, 9, tzinfo=timezone.utc),
        datetime(2026, 1, 10, 10, tzinfo=timezone.utc),
    ]


@pytest.mark.parametrize(
    "answer",
    [
        (0, "/etc/localtime\n", ""),
        (0, "/usr/share/zoneinfo/No/Such_Zone\n", ""),
        (0, "/usr/share/zoneinfo/../../../etc/passwd\n", ""),
        (0, "/usr/share/zoneinfo/\n", ""),
        (1, "", ""),
    ],
    ids=["no name", "unknown here", "no zone's name", "empty", "refused"],
)
async def test_a_zone_that_cannot_be_named_falls_back_to_the_offset(on_node, answer):
    on_node["readlink"] = answer
    on_node["date"] = (0, "+0200\n", "")
    assert (await _api._node_time_zone(_NODE)).utcoffset(None) == timedelta(hours=2)


async def test_a_line_just_written_on_a_node_west_of_utc_is_shown(on_node, monkeypatch):
    """Read as UTC, its local time is five hours old: the last hour of that node's log was empty."""
    written = datetime.now(timezone.utc).replace(microsecond=0)
    local = written.astimezone(timezone(timedelta(hours=-5)))
    on_node["date"] = (0, "-0500\n", "")
    on_node["tail"] = (0, f"{local:%Y-%m-%d %H:%M:%S},000 - worker - INFO - now", "")
    monkeypatch.setattr(_api, "_app_log_file_of", AsyncMock(return_value="worker-error.log"))
    monkeypatch.setattr(_api, "_require_online_node", AsyncMock(return_value=_NODE))
    answer = await _api._get_app_logs_core(db=None, node_id="node-1", service="worker", hours=1)
    assert [entry.timestamp for entry in answer.entries] == [written]
