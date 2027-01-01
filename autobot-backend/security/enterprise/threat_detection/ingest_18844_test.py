# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An agent tool call reported by the AI-line gate is not an API request, and never a session-id "user" (#18844).

Root cause: ``enforce_line`` audited every allowed tool call with the chat session id as ``user_id``, and the
ingest read any unrecognised bus action as ``api_request``; ``APIAbuseAnalyzer`` then scored each first-seen
"endpoint" for that pseudo-user as ``unusual_endpoint_access`` and rate-limited it.
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, patch

import pytest

from security.enterprise.threat_detection.analyzers.api_abuse import APIAbuseAnalyzer
from security.enterprise.threat_detection.ingest import audit_event_to_engine_event, engine_action
from security.enterprise.threat_detection.models import SecurityEvent
from services import ai_line_enforcement as enforcement
from services.ai_line_enforcement import LineVerdict, Outcome
from testkit.fake_async_session import FakeAsyncSession


@pytest.mark.parametrize("stored", ["ai_line.run", "ai_line.hold", "ai_line.refuse"])
def test_ai_line_reports_are_not_api_requests(stored: str) -> None:
    assert engine_action(stored) == "agent_action"
    payload = {"id": "e", "action": stored, "actor_id": "alice", "occurred_at": time.time(), "outcome": "success"}
    assert not SecurityEvent(raw_event=audit_event_to_engine_event(payload)).is_api_request()


@pytest.mark.asyncio
async def test_the_api_abuse_analyzer_ignores_an_agent_action_but_still_sees_a_real_request() -> None:
    def event(action: str) -> SecurityEvent:
        payload = {"id": "e", "action": action, "actor_id": "u", "occurred_at": time.time(), "outcome": "success"}
        return SecurityEvent(raw_event=audit_event_to_engine_event(payload))

    ctx = type("Ctx", (), {"config": {"thresholds": {"api_rate_limit_per_minute": 0}}})()
    ctx.count_recent_api_requests = lambda *_: 5
    ctx.get_user_profile = lambda _u: None
    ctx.count_recent_actions = lambda *_: 0
    analyzer = APIAbuseAnalyzer.__new__(APIAbuseAnalyzer)

    assert await analyzer.analyze(event("ai_line.run"), ctx) is None
    assert await analyzer.analyze(event("knowledge.search"), ctx) is not None  # real API abuse stays detected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("user", "expected"), [("alice", "alice"), (None, f"{enforcement.ENFORCEMENT_REQUESTER_PREFIX}:chat-session-1")]
)
async def test_the_report_names_the_user_not_the_session(user, expected) -> None:
    resolution = type("R", (), {"key": "k", "source": "s"})()
    verdict = LineVerdict(Outcome.RUN, resolution)
    with patch.object(enforcement, "audit_log", AsyncMock()) as audit:
        await enforcement._report(verdict, "chat-session-1", "chat_tool", user_id=user)

    assert audit.await_args.kwargs["user_id"] == expected
    assert audit.await_args.kwargs["session_id"] == "chat-session-1"


def _agent_event(user: str = "alice") -> SecurityEvent:
    payload = {"id": "e", "action": "ai_line.run", "actor_id": user, "occurred_at": time.time(), "outcome": "success"}
    return SecurityEvent(raw_event=audit_event_to_engine_event(payload))


def _ctx(recent: int, thresholds: dict | None = None):
    ctx = type("Ctx", (), {"config": {"thresholds": thresholds or {}}})()
    ctx.count_recent_actions = lambda *_: recent
    return ctx


@pytest.mark.asyncio
async def test_a_flood_of_agent_actions_for_one_user_is_a_threat_with_the_configured_limit() -> None:
    analyzer = APIAbuseAnalyzer.__new__(APIAbuseAnalyzer)
    threat = await analyzer.analyze(_agent_event(), _ctx(31, {"agent_action_rate_limit_per_minute": 30}))
    assert threat is not None and threat.details["abuse_patterns"] == ["agent_action_rate_exceeded"]
    assert threat.details["rate_limit"] == 30 and threat.user_id == "alice"
    assert await analyzer.analyze(_agent_event(), _ctx(30, {"agent_action_rate_limit_per_minute": 30})) is None


@pytest.mark.asyncio
async def test_the_default_limit_is_the_env_backed_constant_not_a_literal() -> None:
    from security.enterprise.threat_detection.analyzers.api_abuse import AGENT_ACTION_RATE_LIMIT_PER_MINUTE as LIMIT

    analyzer = APIAbuseAnalyzer.__new__(APIAbuseAnalyzer)
    assert await analyzer.analyze(_agent_event(), _ctx(LIMIT)) is None
    assert await analyzer.analyze(_agent_event(), _ctx(LIMIT + 1)) is not None


def test_the_history_counts_only_this_users_agent_actions_in_the_window() -> None:
    from collections import deque

    from autobot_shared.time_utils import utc_timestamp
    from security.enterprise.threat_detection.models import EventHistory

    now = utc_timestamp()
    rows = [{"timestamp": now, "user_id": u, "action": a} for u, a in [("alice", "agent_action")] * 3]
    rows += [
        {"timestamp": now, "user_id": "bob", "action": "agent_action"},
        {"timestamp": now, "user_id": "alice", "action": "api_request"},
    ]
    assert EventHistory(events=deque(rows)).count_recent_actions("alice", "agent_action", 1) == 3


def test_an_expired_row_analysed_late_does_not_end_the_count() -> None:
    from collections import deque
    from datetime import timedelta

    from autobot_shared.time_utils import now_utc, utc_timestamp
    from security.enterprise.threat_detection.models import EventHistory

    old = (now_utc() - timedelta(minutes=30)).isoformat()
    now = utc_timestamp()
    rows = [{"timestamp": now, "user_id": "alice", "action": "agent_action"}] * 2
    rows += [{"timestamp": old, "user_id": "alice", "action": "agent_action"}]  # analysed after the in-window rows
    rows += [{"timestamp": now, "user_id": "alice", "action": "agent_action"}]
    assert EventHistory(events=deque(rows)).count_recent_actions("alice", "agent_action", 1) == 3


def _history_with_expired_row_between(**fresh):
    from collections import deque
    from datetime import timedelta

    from autobot_shared.time_utils import now_utc, utc_timestamp
    from security.enterprise.threat_detection.models import EventHistory

    old = (now_utc() - timedelta(days=2)).isoformat()
    fresh_row = {"timestamp": utc_timestamp(), "user_id": "alice", **fresh}
    return EventHistory(events=deque([dict(fresh_row), {**fresh_row, "timestamp": old}, dict(fresh_row)]))


def test_api_request_count_skips_an_expired_row_instead_of_stopping() -> None:
    h = _history_with_expired_row_between(action="api_request", source_ip="1.2.3.4")
    assert h.count_recent_api_requests("alice", "1.2.3.4", 5) == 2


def test_action_frequency_skips_an_expired_row_instead_of_stopping() -> None:
    h = _history_with_expired_row_between(action="file_read")
    assert h.get_recent_action_frequency("alice", "file_read", 1) == 2


def test_failure_count_skips_an_expired_row_instead_of_stopping() -> None:
    h = _history_with_expired_row_between(action="authentication", outcome="failure")
    assert h.count_recent_failures("alice", "9.9.9.9", 5) == 2


def test_endpoint_usage_skips_an_expired_row_instead_of_stopping() -> None:
    h = _history_with_expired_row_between(action="api_request", resource="/x")
    assert h.get_recent_endpoint_usage("alice", "/x", 1) == 2


def test_each_row_timestamp_is_parsed_once_across_counter_calls() -> None:
    from collections import deque
    from unittest.mock import patch

    from security.enterprise.threat_detection import models

    models._epoch.cache_clear()
    stamps = [f"2030-01-01T00:00:{i:02d}+00:00" for i in range(30)]
    rows = [{"timestamp": s, "user_id": "alice", "action": "agent_action"} for s in stamps]
    history = models.EventHistory(events=deque(rows))
    with patch.object(models, "parse_utc_iso", wraps=models.parse_utc_iso) as parse:
        for _ in range(5):
            history.count_recent_actions("alice", "agent_action", 1)
            history.get_recent_action_frequency("alice", "agent_action")
    assert parse.call_count == len(stamps)


def test_rows_without_a_timestamp_count_as_current_and_never_enter_the_epoch_cache() -> None:
    from collections import deque

    from security.enterprise.threat_detection.models import EventHistory, _epoch

    _epoch.cache_clear()
    rows = deque({"action": "authentication", "outcome": "failure", "user_id": "u"} for _ in range(5))
    history = EventHistory(events=rows)
    assert history.count_recent_failures("u", "ip", 5) == 5
    assert history.count_recent_failures("u", "ip", 5) == 5
    assert _epoch.cache_info().currsize == 0


# --- pause_agent response (#21853) -------------------------------------------------------------------------------

COMPANY, AGENT = "11111111-1111-1111-1111-111111111111", "agent-7"


def _flood_threat(details: dict | None = None):
    payload = {
        "id": "e",
        "action": "ai_line.run",
        "actor_id": "alice",
        "occurred_at": time.time(),
        "outcome": "success",
        "metadata": details if details is not None else {"company_id": COMPANY, "agent_id": AGENT},
    }
    event = SecurityEvent(raw_event=audit_event_to_engine_event(payload))
    analyzer = APIAbuseAnalyzer.__new__(APIAbuseAnalyzer)
    return asyncio.run(analyzer.analyze(event, _ctx(500, {"agent_action_rate_limit_per_minute": 30})))


def _bare_engine(auto_pause: bool | None):
    from security.enterprise.threat_detection.engine import ThreatDetectionEngine

    engine = ThreatDetectionEngine.__new__(ThreatDetectionEngine)
    engine.learner = None
    engine.config = {"response_actions": {} if auto_pause is None else {"auto_pause_agent": auto_pause}}
    return engine


def _respond(engine, threat):
    """Run the response actions with the pause control and the alert both observed."""
    from llc.services.controls_service import ControlsService

    pause = AsyncMock(return_value=True)
    alert = AsyncMock()
    with (
        patch.object(ControlsService, "auto_pause_agent", pause),
        patch("user_management.database.get_async_session_factory", lambda: FakeAsyncSession),
        patch.object(type(engine), "_send_security_alert", alert),
    ):
        asyncio.run(engine._execute_response_actions(threat))
    return pause, alert


def test_a_volume_threat_pauses_the_attributed_agent_when_the_key_is_on() -> None:
    pause, alert = _respond(_bare_engine(True), _flood_threat())
    pause.assert_awaited_once()
    assert pause.await_args.args[1:3] == (COMPANY, AGENT)
    assert "service:threat-detection" in pause.await_args.args[3]
    alert.assert_awaited_once()


@pytest.mark.parametrize("auto_pause", [False, None])  # None: the key is absent -- default OFF
def test_a_volume_threat_only_alerts_when_the_key_is_off_or_absent(auto_pause) -> None:
    pause, alert = _respond(_bare_engine(auto_pause), _flood_threat())
    pause.assert_not_awaited()
    alert.assert_awaited_once()


@pytest.mark.parametrize("details", [{}, {"company_id": COMPANY}, {"agent_id": AGENT}])
def test_a_threat_that_names_no_company_or_agent_alerts_and_never_pauses(details) -> None:
    pause, alert = _respond(_bare_engine(True), _flood_threat(details))
    pause.assert_not_awaited()
    alert.assert_awaited_once()


def test_ai_line_change_is_not_an_agent_action_but_the_gate_outcomes_are() -> None:
    from security.enterprise.threat_detection.ingest import AGENT_ACTIONS, DEFAULT_ENGINE_ACTION

    assert engine_action("ai_line.change") == DEFAULT_ENGINE_ACTION != "agent_action"
    assert {engine_action(f"ai_line.{o.value}") for o in Outcome} == {"agent_action"}
    assert AGENT_ACTIONS == {f"ai_line.{o.value}" for o in Outcome}  # the gate's outcome actions, no more


def _two_agent_threat(flooder: str, other: str = "agent-8"):
    """One user with two agents; only ``flooder``'s own actions crossed the limit."""
    from collections import deque

    from autobot_shared.time_utils import utc_timestamp
    from security.enterprise.threat_detection.models import EventHistory

    now = utc_timestamp()
    rows = [
        {
            "timestamp": now,
            "user_id": "alice",
            "action": "agent_action",
            "details": {"agent_id": flooder, "company_id": COMPANY},
        }
    ] * 40
    rows += [
        {
            "timestamp": now,
            "user_id": "alice",
            "action": "agent_action",
            "details": {"agent_id": other, "company_id": COMPANY},
        }
    ] * 5
    ctx = type("Ctx", (), {"config": {"thresholds": {"agent_action_rate_limit_per_minute": 30}}})()
    history = EventHistory(events=deque(rows))
    ctx.count_recent_actions = history.count_recent_actions

    def threat_for(agent: str):
        payload = {
            "id": "e",
            "action": "ai_line.run",
            "actor_id": "alice",
            "occurred_at": time.time(),
            "outcome": "success",
            "metadata": {"company_id": COMPANY, "agent_id": agent},
        }
        event = SecurityEvent(raw_event=audit_event_to_engine_event(payload))
        return asyncio.run(APIAbuseAnalyzer.__new__(APIAbuseAnalyzer).analyze(event, ctx))

    return threat_for


def test_the_same_agent_id_in_two_companies_is_not_pooled() -> None:
    from collections import deque

    from autobot_shared.time_utils import utc_timestamp
    from security.enterprise.threat_detection.models import EventHistory

    now = utc_timestamp()
    base = {"timestamp": now, "user_id": "alice", "action": "agent_action"}
    rows = [{**base, "details": {"agent_id": AGENT, "company_id": COMPANY}}] * 4
    rows += [{**base, "details": {"agent_id": AGENT, "company_id": "other-company"}}] * 3
    history = EventHistory(events=deque(rows))
    assert history.count_recent_actions("alice", "agent_action", 1, AGENT, COMPANY) == 4
    assert history.count_recent_actions("alice", "agent_action", 1, AGENT, "other-company") == 3
    assert history.count_recent_actions("alice", "agent_action", 1, AGENT) == 7


def test_only_the_agent_whose_own_actions_crossed_the_limit_is_paused() -> None:
    threat_for = _two_agent_threat("agent-7")
    assert "pause_agent" in threat_for("agent-7").mitigation_actions
    quiet = threat_for("agent-8")  # the user's pooled volume is over the limit, this agent's own is not
    assert quiet is not None and "pause_agent" not in quiet.mitigation_actions
    assert "alert_security_team" in quiet.mitigation_actions


def test_a_company_paired_with_another_companys_agent_pauses_nothing() -> None:
    from llc.services.controls_service import ControlsService
    from security.enterprise.threat_detection import response_actions

    # The real ControlsService runs; its company-scoped pause matches no row and the re-read finds none either.
    async def no_row(*_args):
        return None

    with (
        patch.object(ControlsService, "_pause_row", no_row),
        patch.object(ControlsService, "_get_agent_row", no_row),
        patch("user_management.database.get_async_session_factory", lambda: FakeAsyncSession),
        patch.object(response_actions.logger, "warning") as warning,
    ):
        asyncio.run(response_actions.pause_flooding_agent(_flood_threat()))
    assert "is not in company" in warning.call_args.args[0]


def test_the_default_config_and_the_shipped_yaml_both_leave_the_pause_off() -> None:
    from pathlib import Path

    import yaml

    assert _bare_engine(None)._get_default_config()["response_actions"]["auto_pause_agent"] is False
    shipped = next(
        p / "autobot-infrastructure/shared/config/security/threat_detection.yaml"
        for p in Path(__file__).resolve().parents
        if (p / "autobot-infrastructure/shared/config/security/threat_detection.yaml").is_file()
    )
    assert yaml.safe_load(shipped.read_text(encoding="utf-8"))["response_actions"]["auto_pause_agent"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("company", "agent", "expected"),
    [
        (COMPANY, AGENT, {"company_id": COMPANY, "agent_id": AGENT}),
        (None, None, {}),
        (COMPANY, None, {"company_id": COMPANY}),
    ],
)
async def test_the_report_names_the_company_and_agent_only_when_known(company, agent, expected) -> None:
    resolution = type("R", (), {"key": "k", "source": "s"})()
    with patch.object(enforcement, "audit_log", AsyncMock()) as audit:
        verdict = LineVerdict(Outcome.RUN, resolution)
        await enforcement._report(verdict, "s1", "agent_terminal", False, "u", company, agent)
    details = audit.await_args.kwargs["details"]
    assert {k: v for k, v in details.items() if k in {"company_id", "agent_id"}} == expected


def _emitted_labels() -> set[str]:
    """Every string a ``mitigation_actions=[...]`` in an analyzer module lists."""
    import ast
    from pathlib import Path

    from autobot_shared.testfile_names import is_test_filename

    labels: set[str] = set()
    for path in (Path(__file__).parent / "analyzers").glob("*.py"):
        if is_test_filename(path.name, include_js=False, include_conftest=False):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.keyword) and node.arg == "mitigation_actions":
                consts = (c.value for c in ast.walk(node.value) if isinstance(c, ast.Constant))
                found = {v for v in consts if isinstance(v, str)}
                assert found, f"{path.name}:{node.lineno}: mitigation_actions= has no string literal to read"
                labels |= found
    return labels


def test_every_emitted_mitigation_label_has_a_handler_or_is_listed_as_advisory() -> None:
    from security.enterprise.threat_detection.response_actions import ADVISORY_ONLY

    emitted = _emitted_labels()
    assert {"pause_agent", "block_ip", "alert_security_team"} <= emitted  # the scan reads the analyzers at all
    engine, dummy = _bare_engine(None), _flood_threat()
    handled = {label for label in emitted if engine._get_response_action_handler(label, dummy)}
    assert {"pause_agent", "block_ip", "quarantine_file", "rate_limit_user", "alert_security_team"} == handled
    assert emitted - handled == ADVISORY_ONLY & emitted == ADVISORY_ONLY  # no unhandled, unlisted label; no stale entry
    assert ADVISORY_ONLY == {  # exact membership: the set may only shrink (#22467)
        "block_command",
        "document_incident",
        "enhanced_monitoring",
        "lock_account",
        "monitor_api_usage",
        "monitor_user",
        "quarantine_session",
        "require_additional_auth",
        "require_manager_approval",
        "scan_with_antivirus",
    }


def test_an_unknown_label_is_warned_about_but_an_advisory_one_is_not() -> None:
    from security.enterprise.threat_detection import response_actions

    with patch.object(response_actions.logger, "warning") as warning:
        response_actions.warn_unhandled("lock_account")
        warning.assert_not_called()
        response_actions.warn_unhandled("brand_new_label")
    assert warning.call_args.args[1] == "brand_new_label"
