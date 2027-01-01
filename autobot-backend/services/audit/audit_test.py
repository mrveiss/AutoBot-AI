# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The canonical audit service records and answers every audit question (#17225).

Covers the write path (every producer lands its own category and action), the
cross-thread hand-off, the read filters, and the one retention path.
"""

import asyncio
import json
import threading
import time
import types
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services.audit import audit, store
from services.audit.projection import UNIFIED_KEY, category_key
from services.audit.purge import purge_expired
from services.audit.retention import RETENTION_DAYS, ttl_seconds
from services.audit.taxonomy import (
    AuditAction,
    AuditCategory,
    AuditEvent,
    AuditFilter,
    ComplianceEventType,
    action_name,
)

_DAY = 24 * 3600


def _event(category=AuditCategory.SECURITY, action="x", actor="alice", at=None, **kw) -> AuditEvent:
    return AuditEvent(category=category, action=action, actor_id=actor, occurred_at=at or time.time(), **kw)


def _captured(run_redis_write):
    """The coroutine handed to the patched ``run_redis_write``."""
    return run_redis_write.call_args.args[0]


async def _record_of(emit_call) -> AuditEvent:
    """Run *emit_call* and return the event that reached ``record``."""
    seen = []

    async def fake_record(event):
        seen.append(event)

    with (
        patch.object(audit, "record", side_effect=fake_record),
        patch.object(audit, "run_redis_write") as rrw,
    ):
        emit_call()
        await _captured(rrw)
    return seen[0]


class TestEveryProducerRecordsItsOwnEvent:
    @pytest.mark.asyncio
    async def test_emit_of_an_audit_event_keeps_its_category_and_action(self) -> None:
        """#17225 regression: `emit` was shadowed by a ComplianceEventType bridge, so this was COMPLIANCE/repr."""
        ev = _event(category=AuditCategory.GOVERNANCE, action="task.claim")
        got = await _record_of(lambda: audit.emit(ev))
        assert got is ev
        assert got.category is AuditCategory.GOVERNANCE and got.action == "task.claim"

    @pytest.mark.asyncio
    async def test_emit_compliance_takes_an_event_type(self) -> None:
        got = await _record_of(lambda: audit.emit_compliance(ComplianceEventType.USER_LOGIN, "bob", ip_address="ip"))
        assert (got.category, got.action, got.actor_id) == (
            AuditCategory.COMPLIANCE,
            "auth.login",
            "bob",
        )  # #18716: stored canonical

    @pytest.mark.asyncio
    async def test_a_legacy_spelling_is_recorded_in_its_canonical_form(self) -> None:
        got = await _record_of(lambda: audit.emit_compliance("config.changed", "bob"))
        assert got.action == "config.update"  # #18716

    @pytest.mark.asyncio
    async def test_emit_compliance_without_an_actor_is_the_system(self) -> None:
        got = await _record_of(lambda: audit.emit_compliance("config.changed", None))
        assert got.actor_id == "system"

    @pytest.mark.asyncio
    async def test_audit_record_is_a_security_event(self) -> None:
        got = await _record_of(lambda: audit.audit_record("carol", AuditAction.API_KEY_CREATE, outcome="denied"))
        assert (got.category, got.action, got.actor_id, got.outcome) == (
            AuditCategory.SECURITY,
            "api_key.create",
            "carol",
            "denied",
        )


class TestCrossThreadHandOff:
    @pytest.mark.asyncio
    async def test_a_thread_without_a_loop_hands_its_write_to_the_serving_loop(self) -> None:
        recorded = asyncio.Event()

        async def fake_record(event):
            recorded.set()

        with patch.object(audit, "record", side_effect=fake_record):
            audit._remember_loop()
            results = []
            worker = threading.Thread(target=lambda: results.append(audit.emit(_event())))
            worker.start()
            worker.join()
            await asyncio.wait_for(recorded.wait(), timeout=2)
        assert results == [True]

    @pytest.mark.asyncio
    async def test_drain_waits_for_a_cross_thread_write_and_the_hook_finds_its_loop(self) -> None:
        """#23031: a write handed over from a worker thread is audit work too, even while it runs on the loop."""
        started, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def slow_record(event):
            started.set()
            await release.wait()
            finished.set()

        with patch.object(audit, "record", side_effect=slow_record):
            audit._remember_loop()
            worker = threading.Thread(target=lambda: audit.emit(_event()))
            worker.start()
            worker.join()
            assert asyncio.get_running_loop() in audit.pending_audit_loops()  # queued, not yet started
            await asyncio.wait_for(started.wait(), timeout=2)
            assert asyncio.get_running_loop() in audit.pending_audit_loops()  # running on the loop
            asyncio.get_running_loop().call_later(0.05, release.set)
            await audit.drain()
        assert finished.is_set()
        assert not audit.pending_audit_loops()

    def test_a_write_whose_loop_closed_is_pruned(self) -> None:
        """#23031: a loop that closes before running the hand-over leaves no entry holding it forever."""
        loop = asyncio.new_event_loop()
        coro = asyncio.sleep(0)
        future = asyncio.run_coroutine_threadsafe(coro, loop)  # queued; the loop never runs it
        audit._track_cross_thread(future, loop)
        assert loop in audit.pending_audit_loops()
        assert audit.pending_cross_thread_writes() == 1  # what the testkit hook reports when it stays unfinished
        loop.close()
        assert loop not in audit.pending_audit_loops()
        assert audit.pending_cross_thread_writes() == 0
        assert future.cancelled()
        assert future not in audit._CROSS_THREAD_WRITES
        coro.close()

    def test_nothing_to_hand_to_is_reported_not_silent(self) -> None:
        with patch.object(audit, "_LOOP", None), patch.object(audit, "record", new=AsyncMock()):
            assert audit.emit(_event()) is False


def _redis_with_pipe():
    pipe = MagicMock()
    pipe.zadd = AsyncMock()
    pipe.expire = AsyncMock()
    pipe.execute = AsyncMock()
    redis = MagicMock()
    redis.pipeline.return_value.__aenter__ = AsyncMock(return_value=pipe)
    redis.pipeline.return_value.__aexit__ = AsyncMock(return_value=False)
    return redis, pipe


class TestWritePath:
    @pytest.mark.asyncio
    async def test_record_writes_the_row_then_the_projection_with_the_table_ttl(self) -> None:
        redis, pipe = _redis_with_pipe()
        insert = AsyncMock()
        ev = _event(category=AuditCategory.KNOWLEDGE)
        with (
            patch.object(store, "insert_event", new=insert),
            patch.object(audit, "get_async_redis_client", new=AsyncMock(return_value=redis)),
            patch.object(audit, "_analyse_for_threats", new=AsyncMock()),
        ):
            await audit.record(ev)
        insert.assert_awaited_once_with(ev)
        keys = [c.args[0] for c in pipe.zadd.call_args_list]
        assert keys == [UNIFIED_KEY, category_key(AuditCategory.KNOWLEDGE)]
        pipe.expire.assert_awaited_once_with(
            category_key(AuditCategory.KNOWLEDGE), ttl_seconds(AuditCategory.KNOWLEDGE)
        )

    @pytest.mark.asyncio
    async def test_a_refused_row_is_counted_and_the_projection_still_written(self) -> None:
        redis, pipe = _redis_with_pipe()
        with (
            patch.object(store, "insert_event", new=AsyncMock(side_effect=OSError("db down"))),
            patch.object(audit, "record_audit_write_failure_safely") as counted,
            patch.object(audit, "get_async_redis_client", new=AsyncMock(return_value=redis)),
            patch.object(audit, "_analyse_for_threats", new=AsyncMock()),
        ):
            await audit.record(_event(action="denied.thing"))
        counted.assert_called_once_with("denied.thing", "OSError")
        assert pipe.zadd.await_count == 2

    @pytest.mark.asyncio
    async def test_a_skipped_projection_is_counted_when_redis_is_unavailable(self) -> None:
        with (
            patch.object(audit, "record_audit_write_failure_safely") as counted,
            patch.object(audit, "get_async_redis_client", new=AsyncMock(return_value=None)),
        ):
            await audit._project(_event(action="skipped.thing"))
        counted.assert_called_once_with("skipped.thing", "projection:redis_unavailable")

    @pytest.mark.asyncio
    async def test_a_projection_with_redis_available_counts_nothing(self) -> None:
        redis, _pipe = _redis_with_pipe()
        with (
            patch.object(audit, "record_audit_write_failure_safely") as counted,
            patch.object(audit, "get_async_redis_client", new=AsyncMock(return_value=redis)),
        ):
            await audit._project(_event(action="ok.thing"))
        counted.assert_not_called()

    @pytest.mark.asyncio
    async def test_retention_not_applied_is_counted_when_redis_is_unavailable(self) -> None:
        with (
            patch.object(audit, "record_audit_write_failure_safely") as counted,
            patch.object(audit, "get_async_redis_client", new=AsyncMock(return_value=None)),
        ):
            result = await audit.apply_retention()
        assert result.errors == 1
        counted.assert_called_once_with("retention", "redis_unavailable")

    @pytest.mark.asyncio
    async def test_threat_analysis_runs_even_when_storage_is_down(self) -> None:
        analyse = AsyncMock()
        with (
            patch.object(store, "insert_event", new=AsyncMock(side_effect=OSError)),
            patch.object(audit, "get_async_redis_client", new=AsyncMock(return_value=None)),
            patch.object(audit, "_analyse_for_threats", new=analyse),
        ):
            await audit.record(_event())
        analyse.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_the_projection_is_rebuilt_from_the_rows(self) -> None:
        redis, pipe = _redis_with_pipe()
        rows = [_event(action="a").to_dict(), _event(action="b").to_dict()]
        with (
            patch.object(store, "select_events", new=AsyncMock(return_value=rows)) as select,
            patch.object(audit, "get_async_redis_client", new=AsyncMock(return_value=redis)),
        ):
            assert await audit.rebuild_projection(from_ts=0.0) == 2
        assert select.call_args.args[0] == AuditFilter(from_ts=0.0)
        assert pipe.zadd.await_count == 4


class TestReadPath:
    def test_filter_fields_are_anded(self) -> None:
        ev = _event(resource_type="fact", resource_id="f1", metadata={"organization_id": "o1"}).to_dict()
        assert AuditFilter(resource_type="fact", resource_id="f1", metadata=(("organization_id", "o1"),)).matches(ev)
        assert not AuditFilter(resource_type="fact", resource_id="f2").matches(ev)
        assert not AuditFilter(metadata=(("organization_id", "o2"),)).matches(ev)
        assert AuditFilter(actions=frozenset({"x", "y"})).matches(ev)
        assert not AuditFilter(actions=frozenset({"y"})).matches(ev)

    def test_an_action_filter_also_matches_the_spellings_stored_before_18716(self) -> None:
        old = _event(AuditCategory.SECURITY, "login_successful", "alice").to_dict()
        assert AuditFilter(action="auth.login").matches(old)
        assert AuditFilter(actions=frozenset({"auth.login", "x"})).matches(old)
        assert AuditFilter(action="login_successful").matches(old)  # asking in the old spelling still works
        assert not AuditFilter(action="auth.logout").matches(old)

    def test_the_action_filter_reaches_sql_with_every_stored_spelling(self) -> None:
        from sqlalchemy.dialects import postgresql

        from services.audit import store

        sql = str(store.where_clauses(AuditFilter(action="auth.login"))[0].compile(dialect=postgresql.dialect()))
        assert "audit_logs.action IN" in sql

    def test_a_stored_legacy_row_is_found_by_the_canonical_filter_in_sql(self) -> None:
        """The SQL path (not only ``matches``) must expand the filter to the spellings rows were stored under."""
        from sqlalchemy.dialects import postgresql

        clauses = store.where_clauses(AuditFilter(action="auth.login"))
        sql = " AND ".join(
            str(c.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})) for c in clauses
        )
        for stored in ("auth.login", "login_success", "login_failed", "user.login", "login"):
            assert f"'{stored}'" in sql
        assert "'auth.logout'" not in sql

    def test_one_query_answers_user_in_window_across_categories(self) -> None:
        """ "Everything for user U in window W" is one statement on audit_logs, any category."""
        from sqlalchemy.dialects import postgresql

        clauses = store.where_clauses(AuditFilter(actor_id="u", from_ts=0.0, to_ts=60.0))
        sql = " AND ".join(str(c.compile(dialect=postgresql.dialect())) for c in clauses)
        assert "audit_logs.actor = " in sql
        assert "audit_logs.created_at >= " in sql and "audit_logs.created_at <= " in sql
        assert "category" not in sql

    def test_every_filter_field_becomes_a_predicate(self) -> None:
        flt = AuditFilter(
            category=AuditCategory.KNOWLEDGE,
            actions=frozenset({"share"}),
            session_id="s",
            outcome="denied",
            resource_type="fact",
            resource_id="f1",
            metadata=(("organization_id", "o1"),),
            chain_seq=7,
        )
        assert len(store.where_clauses(flt)) == 8

    @pytest.mark.asyncio
    async def test_one_chain_entry_is_found_whatever_its_category(self) -> None:
        """#22006: a chain verification names entries of every category; the event log alone is compliance only."""
        with patch.object(store, "select_events", new=AsyncMock(return_value=[])) as select:
            await audit.query_events(chain_seq=7)
            await audit.query_events()
        assert [call.args[0] for call in select.await_args_list] == [
            AuditFilter(chain_seq=7),
            AuditFilter(category=AuditCategory.COMPLIANCE),
        ]

    def test_a_row_reads_back_as_the_event_it_was_written_from(self) -> None:
        ev = _event(AuditCategory.COMPLIANCE, "user.login", "alice", at=1_700_000_000.0, resource_id="/api/x")
        row = store._row_for(ev)
        got = store.row_to_event(row)
        assert row.action == "auth.login"  # pinned literally so the expected value above cannot drift with the mapping
        assert {k: got[k] for k in ("id", "category", "action", "actor_id", "resource_id", "occurred_at")} == {
            "id": ev.id,
            "category": "compliance",
            "action": action_name(ev.action),  # the write is canonical (#18716): "user.login" is stored as "auth.login"
            "actor_id": "alice",
            "resource_id": "/api/x",
            "occurred_at": 1_700_000_000.0,
        }

    @pytest.mark.asyncio
    async def test_an_unreachable_store_is_an_error_not_an_empty_trail(self) -> None:
        """#13258: "nothing recorded" and "cannot tell you" must not both be []."""
        with patch.object(store, "select_events", new=AsyncMock(side_effect=OSError("db down"))):
            with pytest.raises(audit.AuditStoreUnavailable):
                await audit.query(actor_id="u")

    @pytest.mark.asyncio
    async def test_an_unreachable_count_is_none_not_zero(self) -> None:
        with patch.object(store, "count_events", new=AsyncMock(side_effect=OSError)):
            assert await audit.count_since(0.0) is None


def _stored(*events: AuditEvent) -> list[str]:
    return [json.dumps(e.to_dict()) for e in events]


def _purge_redis(unified: list[str]) -> MagicMock:
    redis = MagicMock()
    redis.zremrangebyscore = AsyncMock(return_value=1)
    redis.zcount = AsyncMock(return_value=1)
    redis.zrangebyscore = AsyncMock(return_value=unified)
    redis.zrem = AsyncMock()
    return redis


class TestOnePurgePath:
    @pytest.mark.asyncio
    async def test_each_category_is_purged_at_its_own_period(self) -> None:
        now = 1_000_000_000.0
        redis = _purge_redis([])
        await purge_expired(redis, now)
        cutoffs = {c.args[0]: c.args[2] for c in redis.zremrangebyscore.call_args_list}
        for category, days in RETENTION_DAYS.items():
            assert cutoffs[category_key(category)] == now - days * _DAY

    @pytest.mark.asyncio
    async def test_a_cap_only_shortens(self) -> None:
        now = 1_000_000_000.0
        redis = _purge_redis([])
        await purge_expired(redis, now, cap_days=30)
        cutoffs = {c.args[0]: c.args[2] for c in redis.zremrangebyscore.call_args_list}
        assert set(cutoffs.values()) == {now - 30 * _DAY}
        redis.zremrangebyscore.reset_mock()
        await purge_expired(redis, now, cap_days=10_000)
        cutoffs = {c.args[0]: c.args[2] for c in redis.zremrangebyscore.call_args_list}
        assert cutoffs[category_key(AuditCategory.SECURITY)] == now - RETENTION_DAYS[AuditCategory.SECURITY] * _DAY

    @pytest.mark.asyncio
    async def test_the_unified_key_judges_each_member_by_its_category(self) -> None:
        now = 1_000_000_000.0
        age = (RETENTION_DAYS[AuditCategory.SECURITY] + 1) * _DAY
        old_security = _event(AuditCategory.SECURITY, at=now - age)
        old_knowledge = _event(AuditCategory.KNOWLEDGE, at=now - age)
        assert RETENTION_DAYS[AuditCategory.KNOWLEDGE] * _DAY > age, "precondition: knowledge outlives it"
        raws = _stored(old_security, old_knowledge)
        redis = _purge_redis(raws)
        result = await purge_expired(redis, now)
        redis.zrem.assert_awaited_once_with(UNIFIED_KEY, raws[0])
        assert result.errors == 0

    @pytest.mark.asyncio
    async def test_dry_run_counts_and_removes_nothing(self) -> None:
        redis = _purge_redis(_stored(_event(at=1.0)))
        result = await purge_expired(redis, 1_000_000_000.0, dry_run=True)
        redis.zremrangebyscore.assert_not_called()
        redis.zrem.assert_not_called()
        assert result.deleted == len(AuditCategory) + 1


class TestThreatAnalysisFailureLog:
    """#22188: a failed threat-analysis import names the missing module in the log."""

    @pytest.mark.asyncio
    async def test_log_names_the_missing_module(self, caplog: pytest.LogCaptureFixture) -> None:
        failure = ModuleNotFoundError("No module named 'sklearn'", name="sklearn")
        ingest = types.SimpleNamespace(analyze_audit_event=AsyncMock(side_effect=failure))
        with patch.dict("sys.modules", {"security.enterprise.threat_detection.ingest": ingest}):
            with caplog.at_level("ERROR"):
                await audit._analyse_for_threats(_event())
        assert audit._failure_detail(failure) in caplog.text
        assert "ModuleNotFoundError (sklearn)" in caplog.text

    def test_non_import_failure_keeps_the_class_name_only(self) -> None:
        assert audit._failure_detail(RuntimeError("x")) == "RuntimeError"
