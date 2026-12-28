# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the shared user-management async engine plumbing (#22559)."""

import asyncio
import logging
import threading
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from autobot_shared.user_management import database as shared_db
from autobot_shared.user_management.database import (
    LazyEngine,
    create_pooled_engine,
    is_permanent_db_error,
    users_database_health,
    verify_engine,
    verify_with_retry,
)


class _FakeSync:
    def __init__(self):
        self.disposed_with: list = []

    def dispose(self, close=True):
        self.disposed_with.append(close)


class _FakeEngine:
    def __init__(self):
        self.sync_engine = _FakeSync()
        self.disposed = 0

    async def dispose(self):
        self.disposed += 1


class _AuthError(Exception):
    sqlstate = "28P01"


# --- create_pooled_engine -------------------------------------------------------


def test_create_pooled_engine_passes_pool_settings_and_echo(monkeypatch):
    seen = {}
    monkeypatch.setattr(shared_db, "create_async_engine", lambda url, **kw: seen.update(kw, url=url) or "engine")
    monkeypatch.setattr(
        shared_db,
        "database_pool_settings",
        lambda: {"pool_size": 3, "max_overflow": 1, "pool_recycle": 60, "pool_timeout": 5},
    )
    assert create_pooled_engine("postgresql+asyncpg://h/db", echo=True) == "engine"
    assert (seen["pool_size"], seen["max_overflow"], seen["pool_recycle"], seen["pool_timeout"]) == (3, 1, 60, 5)
    assert seen["pool_pre_ping"] is True and seen["echo"] is True and seen["url"].endswith("/db")


def test_create_pooled_engine_bounds_connect_and_command_time(monkeypatch):
    """Both asyncpg bounds are passed, from the registered setting, so a dead idle socket fails fast (#23391)."""
    from autobot_shared.env_registry import REGISTRY

    seen = {}
    monkeypatch.setattr(shared_db, "create_async_engine", lambda url, **kw: seen.update(kw) or "engine")
    monkeypatch.setattr(
        shared_db,
        "database_pool_settings",
        lambda: {"pool_size": 1, "max_overflow": 0, "pool_recycle": 1, "pool_timeout": 1},
    )
    create_pooled_engine("postgresql+asyncpg://h/db")
    bound = shared_db._DRIVER_TIMEOUT_SECONDS
    assert seen["connect_args"] == {"timeout": bound, "command_timeout": bound}
    assert 0 < bound < float("inf")
    assert REGISTRY["AUTOBOT_DB_DRIVER_TIMEOUT_SECONDS"].default == 10.0


def test_create_pooled_engine_defaults_echo_off(monkeypatch):
    seen = {}
    monkeypatch.setattr(shared_db, "create_async_engine", lambda url, **kw: seen.update(kw) or "engine")
    monkeypatch.setattr(
        shared_db,
        "database_pool_settings",
        lambda: {"pool_size": 1, "max_overflow": 0, "pool_recycle": 1, "pool_timeout": 1},
    )
    create_pooled_engine("postgresql+asyncpg://h/db")
    assert seen["echo"] is False


# --- LazyEngine ------------------------------------------------------------------


def test_engine_is_built_once_across_threads():
    holder, built = LazyEngine(), []

    def build():
        built.append(1)
        return _FakeEngine()

    threads = [threading.Thread(target=holder.engine, args=(build,)) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(built) == 1


def test_session_maker_is_cached_and_binds_the_engine():
    holder, engine = LazyEngine(), _FakeEngine()
    first = holder.session_maker(lambda: engine, expire_on_commit=False, autoflush=False)
    assert holder.session_maker(lambda: _FakeEngine()) is first
    assert first.kw["bind"] is engine and first.kw["autoflush"] is False


def test_both_services_sessions_get_the_same_options():
    """#23430: with autoflush on in one service only, the same shared user service behaved differently in each."""
    maker = LazyEngine().session_maker(_FakeEngine)
    assert maker.kw["autoflush"] is False and maker.kw["expire_on_commit"] is False


def test_dispose_resets_both_engine_and_maker():
    holder, engine = LazyEngine(), _FakeEngine()
    holder.session_maker(lambda: engine)
    assert asyncio.run(holder.dispose()) is True
    assert engine.disposed == 1 and holder._engine is None and holder._maker is None
    fresh = _FakeEngine()
    assert holder.session_maker(lambda: fresh).kw["bind"] is fresh  # not the disposed engine


def test_session_maker_never_caches_on_an_engine_disposed_mid_build(monkeypatch):
    """A dispose between fetching the engine and caching the maker must not leave a maker on the dead engine."""
    holder, stale, fresh = LazyEngine(), _FakeEngine(), _FakeEngine()
    real_engine = LazyEngine.engine
    calls = []

    def racing_engine(self, build):
        calls.append(1)
        if len(calls) == 1:
            return stale  # handed out, then disposed before the maker is cached: holder._engine stays None
        return real_engine(self, build)

    monkeypatch.setattr(LazyEngine, "engine", racing_engine)
    maker = holder.session_maker(lambda: fresh)
    assert maker.kw["bind"] is fresh and holder._engine is fresh
    assert len(calls) == 2, "the stale engine was rejected and a live one fetched"


def test_dispose_with_nothing_built_is_a_noop():
    assert asyncio.run(LazyEngine().dispose()) is False


def test_reset_after_fork_replaces_a_held_lock_instead_of_acquiring_it():
    holder, engine = LazyEngine(), _FakeEngine()
    holder.engine(lambda: engine)
    holder._lock.acquire()  # a parent thread held it at fork time
    stale = holder._lock
    assert holder.reset_after_fork() is True
    assert holder._lock is not stale and holder._engine is None and holder._maker is None
    assert engine.sync_engine.disposed_with == [False]  # close=False: parent sockets untouched
    assert holder.engine(_FakeEngine) is not engine  # and the new lock works


def test_reset_after_fork_with_no_engine_reports_false():
    assert LazyEngine().reset_after_fork() is False


# --- permanent-error classification ----------------------------------------------


def test_auth_sqlstate_is_permanent_even_when_wrapped():
    try:
        try:
            raise _AuthError("password authentication failed")
        except _AuthError as inner:
            raise RuntimeError("connect failed") from inner
    except RuntimeError as wrapped:
        assert is_permanent_db_error(wrapped) is True


def test_missing_database_and_error_names_are_permanent():
    class _NoDb(Exception):
        sqlstate = "3D000"

    class InvalidPasswordError(Exception):
        pass

    assert is_permanent_db_error(_NoDb()) and is_permanent_db_error(InvalidPasswordError())


def test_connection_refused_and_timeouts_are_transient():
    assert is_permanent_db_error(ConnectionRefusedError("refused")) is False
    assert is_permanent_db_error(TimeoutError("timed out")) is False


# --- verify_with_retry -----------------------------------------------------------


def _run(verify, **over):
    opts = {"target": "u@h:5432/db", "role": "u", "max_attempts": 3, "delay": 0.0, **over}
    asyncio.run(verify_with_retry(verify, **opts))


def _sleep_counter(monkeypatch):
    sleeps = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(shared_db.asyncio, "sleep", fake_sleep)
    return sleeps


def test_transient_failures_are_retried_then_succeed(monkeypatch):
    sleeps, calls = _sleep_counter(monkeypatch), []

    async def verify():
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionRefusedError("refused")

    _run(verify)
    assert len(calls) == 3 and len(sleeps) == 2


def test_transient_failures_give_up_after_max_attempts(monkeypatch):
    sleeps, calls = _sleep_counter(monkeypatch), []

    async def verify():
        calls.append(1)
        raise ConnectionRefusedError("refused")

    with pytest.raises(RuntimeError, match="unreachable"):
        _run(verify, max_attempts=4)
    assert len(calls) == 4 and len(sleeps) == 3  # no sleep after the last attempt


def test_permanent_failure_fails_fast_without_retry(monkeypatch):
    """Contrast with the transient cases: same verify shape, but exactly one attempt."""
    sleeps, calls = _sleep_counter(monkeypatch), []

    async def verify():
        calls.append(1)
        raise _AuthError("password authentication failed")

    with pytest.raises(RuntimeError, match="credential/authorization.*'u'"):
        _run(verify)
    assert len(calls) == 1 and sleeps == []


def test_max_attempts_below_one_is_rejected():
    async def verify():
        raise AssertionError("must not run")

    with pytest.raises(ValueError):
        _run(verify, max_attempts=0)


# --- verify_engine ----------------------------------------------------------------


class _DbEngine(_FakeEngine):
    """An engine whose connections fail with the given errors, one per attempt, and then answer."""

    url = SimpleNamespace(username="u", host="db-host", port=5432, database="users")

    def __init__(self, *failures, pool=None):
        super().__init__()
        self.failures, self.attempts, self.pool = list(failures), 0, pool

    @asynccontextmanager
    async def connect(self):
        self.attempts += 1
        if self.failures:
            raise self.failures.pop(0)

        async def execute(_statement):
            return None

        yield SimpleNamespace(execute=execute)


def test_a_database_that_is_still_coming_up_is_waited_for(monkeypatch):
    sleeps, engine = _sleep_counter(monkeypatch), _DbEngine(ConnectionRefusedError("refused"))
    asyncio.run(verify_engine(engine))
    assert engine.attempts == 2 and sleeps == [shared_db._INIT_RETRY_DELAY_SECONDS]


def test_a_database_that_never_answers_ends_after_the_registered_attempts(monkeypatch):
    monkeypatch.setattr(shared_db, "_INIT_MAX_ATTEMPTS", 2)
    sleeps, engine = _sleep_counter(monkeypatch), _DbEngine(*[ConnectionRefusedError("refused")] * 9)
    with pytest.raises(RuntimeError, match="unreachable"):
        asyncio.run(verify_engine(engine))
    assert engine.attempts == 2 and len(sleeps) == 1


def test_a_refused_password_is_not_tried_again(monkeypatch):
    sleeps, engine = _sleep_counter(monkeypatch), _DbEngine(_AuthError("password authentication failed"))
    with pytest.raises(RuntimeError):
        asyncio.run(verify_engine(engine))
    assert engine.attempts == 1 and sleeps == []


# --- users_database_health --------------------------------------------------------


def test_a_healthy_database_reports_its_pool():
    pool = SimpleNamespace(size=lambda: 5, checkedout=lambda: 1, overflow=lambda: -4)  # as a pool with room counts it
    found = asyncio.run(users_database_health(lambda: _DbEngine(pool=pool), "Users"))
    assert found == {"status": "healthy", "error": None, "pool": {"size": 5, "in_use": 1, "overflow": 0}}


def test_an_engine_without_a_queue_pool_is_healthy_too():
    found = asyncio.run(users_database_health(lambda: _DbEngine(pool=object()), "Users"))
    assert found == {"status": "healthy", "error": None, "pool": {}}


def test_a_failure_is_named_by_its_class_only(caplog):
    """The answer is public: a driver message can name the host and the role."""
    engine = _DbEngine(ConnectionRefusedError("no route to db-host for role u"))
    found = asyncio.run(users_database_health(lambda: engine, "Users"))
    assert found == {"status": "unhealthy", "error": "ConnectionRefusedError", "pool": {}}
    assert "db-host" not in caplog.text


def test_an_engine_that_cannot_be_built_is_unhealthy():
    def _broken():
        raise ValueError("no password configured")

    assert asyncio.run(users_database_health(_broken, "Users"))["error"] == "ValueError"


def test_a_database_that_hangs_is_reported_within_the_limit(monkeypatch):
    class _Hanging(_DbEngine):
        @asynccontextmanager
        async def connect(self):
            await asyncio.Event().wait()
            yield

    monkeypatch.setattr(shared_db, "_HEALTH_TIMEOUT_SECONDS", 0.01)
    found = asyncio.run(asyncio.wait_for(users_database_health(_Hanging, "Users"), timeout=10))
    assert found == {"status": "unhealthy", "error": "TimeoutError", "pool": {}}


def test_a_lasting_failure_is_logged_once_until_the_database_answers_again(caplog):
    """The SLM runs before AutoBot is installed, and monitoring asks for its health all the time."""

    def _ask(*failures):
        asyncio.run(users_database_health(lambda: _DbEngine(*failures, pool=object()), "Polled"))
        return caplog.text.count("Polled database health check failed")

    refused = ConnectionRefusedError("refused")
    assert [_ask(refused), _ask(refused), _ask(), _ask(refused)] == [1, 1, 1, 2]


def test_the_last_line_of_a_failed_start_has_the_level_the_caller_gives(monkeypatch, caplog):
    _sleep_counter(monkeypatch)
    for level in (logging.CRITICAL, logging.WARNING):
        caplog.clear()
        with pytest.raises(RuntimeError):
            asyncio.run(verify_engine(_DbEngine(_AuthError("password authentication failed")), level=level))
        assert [r.levelno for r in caplog.records if r.name == shared_db.logger.name] == [level]
