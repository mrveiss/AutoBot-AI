# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tests for the Application-log viewer API (#11302).

GET /monitoring/app-logs tails the application-log file of a service registered on a
managed node via the guarded execute primitives from api.nodes_execution
(#3406) — never a shell, never a user-supplied path.

Covers:
- The list of services comes from the node's registry (#22159), through the unit-name rule that every systemd
  template of ours follows; no list of names exists here or in the frontend.
- A `service` that is not registered on the node -> HTTP 400 with no execute-helper call attempted.
- A registered name that could leave the log directory names no file.
- Secret patterns (tokens, passwords, Authorization headers) are redacted.
- Pagination bounds (page/per_page) are honoured.
- severity and q (text) filters narrow the result set.
- A missing log file (non-zero tail exit) yields an empty result that says so, not HTTP 500.
"""

import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml
from fastapi import HTTPException

from autobot_shared.fleet_constants import FLEET_INSTALL_ROOT

# ---------------------------------------------------------------------------
# Path setup — allow importing without full app initialisation
# ---------------------------------------------------------------------------

_backend_root = Path(__file__).parent.parent
sys.path.insert(0, str(_backend_root))

# Stub heavy dependencies before importing the module under test. Mirrors the
# approach in api/nodes_execution_test.py — app_logs.py pulls in config,
# real DB models, and the auth/db service layers, none of which are needed to
# unit-test the app-logs slice.
_models_stub = MagicMock()
for _name in (
    "Deployment",
    "DeploymentStatus",
    "EventSeverity",
    "MaintenanceWindow",
    "Node",
    "NodeEvent",
    "NodeStatus",
    "Service",
    "SystemdState",
):
    setattr(_models_stub, _name, MagicMock())
sys.modules.setdefault("models.database", _models_stub)

_config_stub = MagicMock()
_config_stub.settings = MagicMock(prometheus_url="http://localhost:9090")
sys.modules.setdefault("config", _config_stub)


def _fake_require_permission(_permission):
    async def _dependency():
        return {"sub": "test-admin"}

    return _dependency


_auth_stub = MagicMock()
_auth_stub.require_permission = _fake_require_permission
_auth_stub.get_current_user = AsyncMock(return_value={"sub": "test-admin"})
sys.modules.setdefault("services.auth", _auth_stub)
sys.modules.setdefault("services.database", MagicMock())
sys.modules.setdefault("sqlalchemy", MagicMock())
sys.modules.setdefault("sqlalchemy.ext.asyncio", MagicMock())

# api.nodes_execution helpers are the reused execution primitives (#3406).
# Stubbed here at import time; individual tests monkeypatch the bound
# references on the loaded app_logs module to control behaviour per-case.
sys.modules.setdefault("api", MagicMock())
_nodes_execution_stub = MagicMock()
_nodes_execution_stub._is_local_ip = MagicMock(return_value=True)
_nodes_execution_stub._require_online_node = AsyncMock()
_nodes_execution_stub._run_command = AsyncMock(return_value=(0, "", ""))
_nodes_execution_stub._run_via_ssh = AsyncMock(return_value=(0, "", ""))
sys.modules.setdefault("api.nodes_execution", _nodes_execution_stub)

import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location("app_logs", Path(__file__).parent / "app_logs.py")
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

app_log_files = _mod.app_log_files
# Redaction is now the canonical autobot_shared util (#12242); app_logs calls it directly.
from autobot_shared.security.redaction import redact_text as _redact_app_log_line  # noqa: E402

_parse_app_log_line = _mod._parse_app_log_line
_filter_app_log_entries = _mod._filter_app_log_entries
_paginate_app_log_entries = _mod._paginate_app_log_entries
_tail_app_log_file = _mod._tail_app_log_file
_get_app_logs_core = _mod._get_app_logs_core
AppLogEntry = _mod.AppLogEntry


def _fmt_now() -> str:
    """Format the current UTC time as a log-line timestamp prefix (avoids
    hardcoded dates going stale relative to the `hours` cutoff filter)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S,%f")[:-3]


def _make_node(node_id="node-1", ip="10.0.0.5"):
    node = MagicMock()
    node.node_id = node_id
    node.ip_address = ip
    node.ssh_user = "autobot"
    node.ssh_port = 22
    return node


@pytest.fixture(autouse=True)
def _no_real_query(monkeypatch):
    """The session is a stand-in: the query itself runs in tests/api/test_app_log_services_22159.py."""
    monkeypatch.setattr(_mod, "select", MagicMock())


def _registry(*units: str):
    """A database session whose service registry holds *units* for every node."""
    db = MagicMock()
    db.execute = AsyncMock()
    db.execute.return_value.scalar_one_or_none = MagicMock(return_value="node-1")
    db.execute.return_value.scalars = MagicMock(return_value=MagicMock(all=MagicMock(return_value=list(units))))
    return db


# ---------------------------------------------------------------------------
# app_log_files — the services of a node, named by its registered units
# ---------------------------------------------------------------------------

_ROLES = _backend_root / "ansible" / "roles"
_APPENDS_ERRORS_TO = re.compile(r"^StandardError=append:(.+)/([^/\s]+)$", re.MULTILINE)
_VARIABLE = re.compile(r"\{\{ *([\w.]+) *\}\}")


def _with_role_defaults(value: str, role: Path) -> str:
    """*value* with the role's own defaults filled in, as an install without overrides renders it."""
    defaults = yaml.safe_load((role / "defaults" / "main.yml").read_text(encoding="utf-8"))
    known = {**defaults, "autobot.base_dir": FLEET_INSTALL_ROOT}
    while _VARIABLE.search(value):
        value = _VARIABLE.sub(lambda match: str(known[match.group(1)]), value)
    return value


def _unit_templates() -> dict:
    """Unit name -> (directory, file) its template appends errors to, for every template that logs to a file."""
    found = {}
    for template in _ROLES.glob("*/templates/*.service.j2"):
        match = _APPENDS_ERRORS_TO.search(template.read_text(encoding="utf-8"))
        if match:
            directory = _with_role_defaults(match.group(1), template.parent.parent)
            found[template.name.removesuffix(".service.j2")] = (directory, match.group(2))
    return found


class TestAppLogFiles:
    def test_every_unit_template_that_logs_to_a_file_follows_the_rule(self):
        """The list has no names of its own, so a unit that broke the rule would silently have no log."""
        templates = _unit_templates()
        assert {"autobot-backend", "autobot-ai-stack", "autobot-npu-worker", "autobot-tts-worker"} <= set(templates)
        for unit, (directory, log_file) in templates.items():
            assert directory in _mod.APP_LOG_DIRS, unit
            instance = "blue" if unit.endswith("@") else ""
            assert list(app_log_files([unit + instance]).values()) == [log_file.replace("%i", instance)], unit

    def test_lists_only_our_units_and_sorts_them(self):
        units = ["nginx", "autobot-tts-worker.service", "redis-stack", "autobot-mcp-bridge@default", "autobot-ai-stack"]
        assert app_log_files(units) == {
            "ai-stack": "ai-stack-error.log",
            "mcp-bridge@default": "mcp-bridge-default-error.log",
            "tts-worker": "tts-worker-error.log",
        }

    @pytest.mark.parametrize(
        "unit",
        [
            "autobot-../../etc/passwd",
            "autobot-..",
            "autobot-a/b",
            "autobot-a@../b",
            "autobot-a@",
            "autobot-a b",
            "autobot-a\n",
            "autobot-",
            "autobot-" + "x" * 65,
        ],
    )
    def test_a_registered_name_that_is_no_plain_name_has_no_file(self, unit):
        """The registry holds what the node reported: it is not trusted to name a path."""
        assert app_log_files([unit]) == {}


# ---------------------------------------------------------------------------
# Redaction
# ---------------------------------------------------------------------------


class TestRedaction:
    def test_token_kv_is_redacted(self):
        line = "ERROR auth failed token=abc123SECRET456 for user bob"
        redacted = _redact_app_log_line(line)
        assert "abc123SECRET456" not in redacted
        assert "token=***" in redacted

    def test_password_kv_is_redacted(self):
        line = "connecting with password=hunter2! to db"
        redacted = _redact_app_log_line(line)
        assert "hunter2!" not in redacted
        assert "password=***" in redacted

    def test_authorization_header_is_redacted(self):
        line = "Authorization: Bearer eyJabc.def.ghi more text after"
        redacted = _redact_app_log_line(line)
        assert "eyJabc.def.ghi" not in redacted
        assert "Bearer" not in redacted
        assert "***" in redacted

    def test_non_secret_line_is_unchanged(self):
        line = "2026-07-23 10:00:00,123 INFO worker started successfully"
        assert _redact_app_log_line(line) == line

    def test_parsed_entry_message_is_redacted(self):
        entry = _parse_app_log_line("ERROR api_key=super-secret-value request failed", 1)
        assert "super-secret-value" not in entry.message
        assert entry.severity == "ERROR"


# ---------------------------------------------------------------------------
# Line parsing (timestamp/severity best-effort)
# ---------------------------------------------------------------------------


class TestParseAppLogLine:
    def test_parses_iso_timestamp_and_level(self):
        entry = _parse_app_log_line("2026-07-23 10:00:00,123 - worker - ERROR - boom", 5)
        assert entry.line_number == 5
        assert entry.severity == "ERROR"
        assert entry.timestamp is not None
        assert entry.timestamp.year == 2026

    def test_warn_normalised_to_warning(self):
        entry = _parse_app_log_line("2026-07-23T10:00:00Z WARN disk usage high", 1)
        assert entry.severity == "WARNING"

    def test_unparseable_line_has_none_timestamp_and_severity(self):
        entry = _parse_app_log_line("garbled line with no structure at all", 1)
        assert entry.timestamp is None
        assert entry.severity is None
        assert entry.message == "garbled line with no structure at all"


# ---------------------------------------------------------------------------
# Filtering — severity / q / hours(cutoff)
# ---------------------------------------------------------------------------


class TestFilterAppLogEntries:
    def _entries(self):
        now = datetime.now(timezone.utc)
        return [
            AppLogEntry(line_number=1, timestamp=now, severity="ERROR", message="disk full on /var"),
            AppLogEntry(line_number=2, timestamp=now, severity="INFO", message="heartbeat ok"),
            AppLogEntry(
                line_number=3,
                timestamp=now - timedelta(hours=5),
                severity="ERROR",
                message="stale error before cutoff",
            ),
            AppLogEntry(line_number=4, timestamp=None, severity="WARNING", message="unknown-time warning"),
        ]

    def test_severity_filter(self):
        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        result = _filter_app_log_entries(self._entries(), "error", None, cutoff)
        assert all(e.severity == "ERROR" for e in result)
        assert len(result) == 2

    def test_q_text_filter(self):
        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        result = _filter_app_log_entries(self._entries(), None, "disk", cutoff)
        assert len(result) == 1
        assert "disk full" in result[0].message

    def test_hours_cutoff_excludes_stale_entries(self):
        cutoff = datetime.now(timezone.utc) - timedelta(hours=1)
        result = _filter_app_log_entries(self._entries(), None, None, cutoff)
        messages = [e.message for e in result]
        assert "stale error before cutoff" not in messages
        # Unknown-timestamp entries are kept (best-effort — never dropped blind)
        assert "unknown-time warning" in messages


# ---------------------------------------------------------------------------
# Pagination
# ---------------------------------------------------------------------------


class TestPaginateAppLogEntries:
    def test_pagination_bounds(self):
        entries = [AppLogEntry(line_number=i, message=f"line {i}") for i in range(1, 251)]
        page1, total = _paginate_app_log_entries(entries, page=1, per_page=100)
        assert total == 250
        assert len(page1) == 100
        assert page1[0].line_number == 1

        page3, total3 = _paginate_app_log_entries(entries, page=3, per_page=100)
        assert total3 == 250
        assert len(page3) == 50
        assert page3[0].line_number == 201

        page_out_of_range, _ = _paginate_app_log_entries(entries, page=10, per_page=100)
        assert page_out_of_range == []


# ---------------------------------------------------------------------------
# _tail_app_log_file — a missing file is no log, not an exception
# ---------------------------------------------------------------------------


class TestTailAppLogFile:
    @pytest.mark.asyncio
    async def test_missing_file_is_no_log(self, monkeypatch):
        node = _make_node()
        monkeypatch.setattr(_mod, "_is_local_ip", lambda ip: True)
        monkeypatch.setattr(
            _mod,
            "_run_command",
            AsyncMock(return_value=(1, "", "tail: cannot open '/var/log/autobot/backend-error.log': No such file")),
        )
        lines = await _tail_app_log_file(node, "backend-error.log")
        assert lines is None

    @pytest.mark.asyncio
    async def test_existing_file_returns_lines(self, monkeypatch):
        node = _make_node()
        monkeypatch.setattr(_mod, "_is_local_ip", lambda ip: True)
        monkeypatch.setattr(
            _mod,
            "_run_command",
            AsyncMock(return_value=(0, "line one\nline two\nline three", "")),
        )
        lines = await _tail_app_log_file(node, "backend-error.log")
        assert lines == ["line one", "line two", "line three"]

    @pytest.mark.asyncio
    async def test_a_log_below_the_install_root_is_found_there(self, monkeypatch):
        """The SLM backend's own unit never writes to the first directory."""
        run = AsyncMock(side_effect=[(1, "", "tail: cannot open"), (0, "line", "")])
        monkeypatch.setattr(_mod, "_is_local_ip", lambda ip: True)
        monkeypatch.setattr(_mod, "_run_command", run)
        assert await _tail_app_log_file(_make_node(), "slm-backend-error.log") == ["line"]
        assert [call.args[0][-1] for call in run.await_args_list] == [
            f"{directory}/slm-backend-error.log" for directory in _mod.APP_LOG_DIRS
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("exit_code, answer", [(255, 502), (124, 504)])
    async def test_a_node_that_does_not_answer_is_no_missing_file(self, monkeypatch, exit_code, answer):
        ssh = AsyncMock(return_value=(exit_code, "", "ssh: connect to host"))
        monkeypatch.setattr(_mod, "_is_local_ip", lambda ip: False)
        monkeypatch.setattr(_mod, "_run_via_ssh", ssh)
        with pytest.raises(HTTPException) as failed:
            await _tail_app_log_file(_make_node(), "backend-error.log")
        assert failed.value.status_code == answer
        assert "ssh" not in failed.value.detail
        ssh.assert_awaited_once()

    def test_the_directories_are_absolute_or_the_default_ones(self):
        assert _mod._log_dirs("/srv/logs/:/var/log/autobot") == ("/srv/logs", "/var/log/autobot")
        assert _mod._log_dirs("/srv/logs:relative") == ("/srv/logs",)
        for raw in (None, "", "relative"):
            assert _mod._log_dirs(raw) == _mod._DEFAULT_LOG_DIRS

    @pytest.mark.asyncio
    async def test_remote_node_uses_ssh_helper(self, monkeypatch):
        node = _make_node(ip="10.0.0.9")
        monkeypatch.setattr(_mod, "_is_local_ip", lambda ip: False)
        ssh_mock = AsyncMock(return_value=(0, "remote line", ""))
        monkeypatch.setattr(_mod, "_run_via_ssh", ssh_mock)
        lines = await _tail_app_log_file(node, "celery-error.log")
        assert lines == ["remote line"]
        ssh_mock.assert_awaited_once()
        args = ssh_mock.await_args.args
        assert args[0] == "10.0.0.9"
        assert "tail" in args[3]


# ---------------------------------------------------------------------------
# get_app_logs endpoint — end-to-end with mocked execute helper (no real SSH)
# ---------------------------------------------------------------------------


class TestGetAppLogsEndpoint:
    @pytest.mark.asyncio
    async def test_unregistered_service_rejected_before_any_node_lookup(self, monkeypatch):
        require_online_mock = AsyncMock()
        monkeypatch.setattr(_mod, "_require_online_node", require_online_mock)

        for service in ("celery", "../../etc/shadow", "autobot-backend", "backend-error.log", ""):
            with pytest.raises(HTTPException) as exc_info:
                await _get_app_logs_core(db=_registry("autobot-backend"), node_id="node-1", service=service)
            assert exc_info.value.status_code == 400
            assert "not registered" in exc_info.value.detail
        require_online_mock.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_service_only_this_node_has_is_listed_and_readable(self, monkeypatch):
        """#22159: ai-stack, npu-worker and tts-worker were refused although their files existed."""
        units = ("autobot-ai-stack", "autobot-npu-worker", "autobot-tts-worker", "autobot-only-here", "sshd")
        run = AsyncMock(return_value=(0, f"{_fmt_now()} INFO started", ""))
        monkeypatch.setattr(_mod, "_require_online_node", AsyncMock(return_value=_make_node()))
        monkeypatch.setattr(_mod, "_is_local_ip", lambda ip: True)
        monkeypatch.setattr(_mod, "_run_command", run)

        listed = await _mod.get_app_log_services(db=_registry(*units), _={}, node_id="node-1")
        assert listed.services == ["ai-stack", "npu-worker", "only-here", "tts-worker"]
        for service in listed.services:
            response = await _get_app_logs_core(db=_registry(*units), node_id="node-1", service=service)
            assert (response.total, response.log_available) == (1, True)
            assert run.await_args.args[0][-1] == f"{_mod.APP_LOG_DIRS[0]}/{service}-error.log"

    @pytest.mark.asyncio
    async def test_a_node_without_registered_services_lists_none(self):
        listed = await _mod.get_app_log_services(db=_registry(), _={}, node_id="node-1")
        assert listed.services == []

    @pytest.mark.asyncio
    async def test_seeded_token_is_redacted_in_response(self, monkeypatch):
        node = _make_node()
        now = _fmt_now()
        monkeypatch.setattr(_mod, "_require_online_node", AsyncMock(return_value=node))
        monkeypatch.setattr(_mod, "_is_local_ip", lambda ip: True)
        monkeypatch.setattr(
            _mod,
            "_run_command",
            AsyncMock(return_value=(0, f"{now} ERROR token=leaked-secret-value auth failed", "")),
        )

        response = await _get_app_logs_core(
            db=_registry("autobot-backend"),
            node_id="node-1",
            service="backend",
            hours=24,
        )
        assert response.total == 1
        assert "leaked-secret-value" not in response.entries[0].message
        assert "token=***" in response.entries[0].message

    @pytest.mark.asyncio
    async def test_pagination_query_params_applied(self, monkeypatch):
        node = _make_node()
        raw = "\n".join(f"{_fmt_now()} INFO line {i}" for i in range(30))
        monkeypatch.setattr(_mod, "_require_online_node", AsyncMock(return_value=node))
        monkeypatch.setattr(_mod, "_is_local_ip", lambda ip: True)
        monkeypatch.setattr(_mod, "_run_command", AsyncMock(return_value=(0, raw, "")))

        response = await _get_app_logs_core(
            db=_registry("autobot-backend"),
            node_id="node-1",
            service="backend",
            hours=24,
            page=2,
            per_page=10,
        )
        assert response.total == 30
        assert response.page == 2
        assert response.per_page == 10
        assert len(response.entries) == 10

    @pytest.mark.asyncio
    async def test_severity_filter_applied(self, monkeypatch):
        node = _make_node()
        now = _fmt_now()
        raw = f"{now} ERROR boom one\n{now} INFO all good\n{now} ERROR boom two"
        monkeypatch.setattr(_mod, "_require_online_node", AsyncMock(return_value=node))
        monkeypatch.setattr(_mod, "_is_local_ip", lambda ip: True)
        monkeypatch.setattr(_mod, "_run_command", AsyncMock(return_value=(0, raw, "")))

        response = await _get_app_logs_core(
            db=_registry("autobot-backend"),
            node_id="node-1",
            service="backend",
            severity="error",
            hours=24,
        )
        assert response.total == 2
        assert all(e.severity == "ERROR" for e in response.entries)

    @pytest.mark.asyncio
    async def test_q_filter_applied(self, monkeypatch):
        node = _make_node()
        now = _fmt_now()
        raw = f"{now} INFO disk usage high\n{now} INFO heartbeat ok"
        monkeypatch.setattr(_mod, "_require_online_node", AsyncMock(return_value=node))
        monkeypatch.setattr(_mod, "_is_local_ip", lambda ip: True)
        monkeypatch.setattr(_mod, "_run_command", AsyncMock(return_value=(0, raw, "")))

        response = await _get_app_logs_core(
            db=_registry("autobot-backend"),
            node_id="node-1",
            service="backend",
            q="disk",
            hours=24,
        )
        assert response.total == 1
        assert "disk usage high" in response.entries[0].message

    @pytest.mark.asyncio
    async def test_missing_log_file_returns_empty_not_500(self, monkeypatch):
        node = _make_node()
        monkeypatch.setattr(_mod, "_require_online_node", AsyncMock(return_value=node))
        monkeypatch.setattr(_mod, "_is_local_ip", lambda ip: True)
        monkeypatch.setattr(
            _mod,
            "_run_command",
            AsyncMock(return_value=(1, "", "tail: cannot open: No such file or directory")),
        )

        response = await _get_app_logs_core(
            db=_registry("autobot-backend"),
            node_id="node-1",
            service="backend",
        )
        assert response.total == 0
        assert response.entries == []
        assert response.log_available is False
