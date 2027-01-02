# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The update report route is admin-only, and its deploy query is bounded and parses the log's start (#19962)."""

from __future__ import annotations

import ast
import asyncio
import copy
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from repo_tests._paths import repo_root
from sqlalchemy import Column, DateTime, Integer, select
from sqlalchemy.orm import declarative_base

from tools.lint import _parse_cache as parse_cache

_SOURCE = repo_root() / "autobot-slm-backend" / "api" / "update_report.py"
_Base = declarative_base()


class _Deployment(_Base):
    __tablename__ = "deployments"
    id = Column(Integer, primary_key=True)
    created_at = Column(DateTime(timezone=True))


def _deploy_runs_since():
    """The shipped function, run against a real SQLAlchemy select; the suite stubs its import chain."""
    tree = parse_cache.parse(_SOURCE.read_text(encoding="utf-8"))
    func = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "_deploy_runs_since")
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    namespace = {
        "Deployment": _Deployment,
        "select": select,
        "datetime": datetime,
        "AsyncSession": AsyncSession,
        "DEPLOY_RUNS_LIMIT": 7,
    }
    exec(compile(ast.Module([func], []), str(_SOURCE), "exec"), namespace)  # noqa: S102 - the repo's own source
    return namespace["_deploy_runs_since"]


@pytest.mark.asyncio
async def test_the_query_is_bounded_newest_first_and_reads_a_z_timestamp():
    db = MagicMock()
    db.execute = AsyncMock(return_value=MagicMock(scalars=lambda: MagicMock(all=lambda: ["run"])))
    assert await _deploy_runs_since()(db, "2026-10-30T08:50:00Z") == ["run"]
    query = str(db.execute.await_args.args[0].compile(compile_kwargs={"literal_binds": True}))
    assert "LIMIT 7" in query and "DESC" in query and "2026-10-30 08:50:00" in query


@pytest.mark.asyncio
async def test_no_logged_start_lists_nothing_without_a_query():
    db = MagicMock(execute=AsyncMock())
    assert await _deploy_runs_since()(db, None) == []
    db.execute.assert_not_awaited()


def _report_route(namespace):
    """The shipped route without its decorator and annotations, which need the stubbed import chain."""
    tree = parse_cache.parse(_SOURCE.read_text(encoding="utf-8"))
    shared = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "get_update_report")
    func = copy.deepcopy(shared)  # the cached tree belongs to every guard of this process
    func.decorator_list, func.returns = [], None
    for arg in func.args.args:
        arg.annotation = None
    exec(compile(ast.Module([func], []), str(_SOURCE), "exec"), namespace)  # noqa: S102 - the repo's own source
    return namespace["get_update_report"]


@pytest.mark.asyncio
async def test_the_log_is_read_off_the_event_loop_and_the_database_on_it(monkeypatch):
    threads = {}

    def note(name, value):
        threads[name] = threading.get_ident()
        return value

    async def runs_since(db, started_at):
        return note("database", [started_at])

    code_sync = SimpleNamespace(_get_slm_deployed_commit=AsyncMock(return_value="abc"))
    monkeypatch.setitem(sys.modules, "api", SimpleNamespace(code_sync=code_sync))
    monkeypatch.setitem(sys.modules, "api.code_sync", code_sync)
    route = _report_route(
        {
            "asyncio": asyncio,
            "SELF_UPDATE_LOG_PATH": "log",
            "read_deploy_activity": AsyncMock(return_value=SimpleNamespace(in_progress=False)),
            "read_self_update_verdict": lambda path, run_alive: note("verdict", SimpleNamespace(run_started_at="then")),
            "build_update_report": lambda path, target, runs, alive: note("report", (target, runs)),
            "_deploy_runs_since": runs_since,
        }
    )
    assert await route(None, None) == ("abc", ["then"])
    loop = threading.get_ident()
    assert threads["database"] == loop
    assert loop not in (threads["verdict"], threads["report"])


def test_the_route_requires_the_admin_permission():
    source = _SOURCE.read_text(encoding="utf-8")
    assert "require_permission(Permission.ADMIN_SYSTEM)" in source
    assert "get_current_user" not in source, "any authenticated user could read raw update errors"
