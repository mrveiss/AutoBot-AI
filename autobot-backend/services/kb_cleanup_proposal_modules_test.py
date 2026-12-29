# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every ``services/*_proposals`` module against the real shared helper (#23552, #17038).

The real proposers, helper and approval gate service run on a SQLite ``approvals`` table that carries each
action's partial unique index, taken from the model or migration that creates it. Only the inputs a proposer
reads from elsewhere (run state, stale ids) are stood in for.
"""

import hashlib
import importlib.util
import re
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, event, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from migrations.pending_unique import pending_where
from models import approval as models
from models.approval import Approval, ApprovalComment, ApprovalStatus, TaskApprovalLink
from services import (
    category_stale_ids_proposals,
    chat_company_proposals,
    conversation_file_cleanup_proposals,
    secret_duplicate_proposals,
    source_code_graph_cleanup_proposals,
    source_run_record_cleanup_proposals,
)
from services.secret_duplicates import GroupVerification, SecretDuplicateGroup, Verdict

_VERSIONS = Path(__file__).resolve().parent.parent / "migrations" / "versions"

#: kind -> (requested_by_agent, context keys)
_SHAPES = {
    "run_record": ("source-run-record-cleanup", {"action", "source_id", "source_name", "record_id"}),
    "code_graph": ("source-code-graph-cleanup", {"action", "source_id", "source_name"}),
    "conversation_file": ("conversation-file-cleanup", {"action", "file_id", "session_id"}),
    "chat_company": ("chat-company-backfill", {"action", "session_id", "company_id"}),
    "secret_duplicate": (
        "secret-duplicate-resolution:alice",
        {"action", "group_digest", "secret_ids", "verified_ids", "versions", "survivor_id", "removal_ids", "reason"},
    ),
    "category": ("category-stale-ids-sweep", {"action", "category_id", "fact_ids"}),
}
_STANDING = {ApprovalStatus.PENDING, ApprovalStatus.REJECTED, ApprovalStatus.REVISION_REQUESTED}


@compiles(JSONB, "sqlite")
def _jsonb_as_json(element, compiler, **kw):
    return "JSON"


def _migration(name: str):
    path = next(_VERSIONS.glob(f"{name}_*.py"))
    spec = importlib.util.spec_from_file_location(f"mig_{name}_modules_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _indexes() -> list[tuple[str, tuple[str, ...], str]]:
    chat, graph, pair = _migration("20261124_124"), _migration("20261221_136"), _migration("20261225_139")
    return [
        (models.PENDING_FILE_CLEANUP_INDEX, ("context ->> 'file_id'",), models.PENDING_FILE_CLEANUP_WHERE),
        (models.PENDING_SOURCE_RUN_RECORD_INDEX, ("context ->> 'source_id'",), models.PENDING_SOURCE_RUN_RECORD_WHERE),
        (chat._INDEX, ("context ->> 'session_id'",), chat._WHERE),
        (graph._INDEX, ("context ->> 'source_id'",), graph._WHERE),
        *((index, keys, pending_where(action)) for index, action, keys in pair._INDEXES),
    ]


def _sqlite_sql(sql: str) -> str:
    return re.sub(r"context ->>? '(\w+)'", r"json_extract(context, '$.\1')", sql)


def _race(monkeypatch, winner: dict, after: int) -> dict:
    """After the ``after``-th read, a concurrent proposer commits ``winner``: the duplicate check missed it."""
    real_execute = AsyncSession.execute
    race = {"reads_left": after, "inserted": False}

    async def racing(self, *args, **kwargs):
        result = await real_execute(self, *args, **kwargs)
        race["reads_left"] -= 1
        if race["reads_left"] == 0:
            async with AsyncSession(self.bind) as other:
                other.add(Approval(**winner))
                await other.commit()
            race["inserted"] = True
        return result

    monkeypatch.setattr(AsyncSession, "execute", racing)
    return race


@pytest.fixture
async def sessions(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'a.db'}")  # canonical: ignore py-adhoc-db-engine

    @event.listens_for(engine.sync_engine, "connect")
    def _add_hash(connection, _record):  # stands in for PostgreSQL's built-in of the same name
        def digest(value, _seed):
            return int.from_bytes(hashlib.sha256(str(value).encode()).digest()[:7], "big")

        connection.create_function("jsonb_hash_extended", 2, digest, deterministic=True)

    async with engine.begin() as conn:
        for model in (Approval, ApprovalComment, TaskApprovalLink):
            await conn.run_sync(model.__table__.create)
        for index, keys, where in _indexes():
            columns = ", ".join(f"({_sqlite_sql(key)})" for key in keys)
            await conn.execute(text(f"CREATE UNIQUE INDEX {index} ON approvals ({columns}) WHERE {_sqlite_sql(where)}"))
    factory = async_sessionmaker(engine, expire_on_commit=False)  # canonical: ignore py-adhoc-db-engine
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: factory)
    monkeypatch.setattr("api.codebase_analytics.run_status.describe_run_state", AsyncMock(return_value={"s": 1}))
    yield factory
    await engine.dispose()


def _verified(subject: str) -> GroupVerification:
    ids = tuple(uuid.uuid5(uuid.NAMESPACE_OID, f"{subject}-{n}") for n in (1, 2))
    group = SecretDuplicateGroup("system", "OPENAI_API_KEY", ids, (1, 1))
    return GroupVerification(group, {ids[0]: Verdict.VERIFIED, ids[1]: Verdict.NOT_VERIFIED})


async def _file(kind: str, factory, monkeypatch, *subjects: str, name: str = "atlas", re_raise: bool = False) -> None:
    """Run *kind*'s proposer for *subjects*, on one shared session where the module shares one."""
    if kind in ("run_record", "code_graph"):
        propose = (
            source_run_record_cleanup_proposals.propose_run_record_removal
            if kind == "run_record"
            else source_code_graph_cleanup_proposals.propose_graph_removal
        )
        for subject in subjects:
            await propose(subject, name)
        return
    if kind == "category":
        stale = {subject: ["f1", "f2"] for subject in subjects}
        monkeypatch.setattr("knowledge.category_stale_ids.find_stale_ids", AsyncMock(return_value=stale))
        await category_stale_ids_proposals.propose_stale_category_ids(None)
        return
    await _file_on_one_session(kind, factory, subjects, name, re_raise)


async def _file_on_one_session(kind: str, factory, subjects: tuple, name: str, re_raise: bool) -> None:
    async with factory() as db:
        if kind == "conversation_file":
            items = [{"file_id": s, "session_id": "c", "original_filename": name, "file_size": 1} for s in subjects]
            await conversation_file_cleanup_proposals.propose_cleanups_for(db, items)
        elif kind == "chat_company":
            chats = [SimpleNamespace(session_id=s, name=name, company_id="co") for s in subjects]
            await chat_company_proposals.propose_assignments_for(db, chats)
        else:
            for subject in subjects:
                await secret_duplicate_proposals.propose_group(db, _verified(subject), "alice", re_raise)


async def _rows(factory) -> list[Approval]:
    async with factory() as db:
        return list((await db.execute(select(Approval))).scalars().all())


async def _set_status(factory, status: ApprovalStatus) -> None:
    async with factory() as db:
        (await db.execute(select(Approval))).scalars().one().status = status.value
        await db.commit()


@pytest.mark.parametrize("kind", _SHAPES)
async def test_requested_by_and_context_keys_are_unchanged(sessions, monkeypatch, kind) -> None:
    await _file(kind, sessions, monkeypatch, "a")

    (row,) = await _rows(sessions)
    agent, keys = _SHAPES[kind]
    assert (row.requested_by_agent, set(row.context)) == (agent, keys)
    assert row.status == ApprovalStatus.PENDING.value


@pytest.mark.parametrize("status", list(ApprovalStatus))
@pytest.mark.parametrize("kind", _SHAPES)
async def test_only_pending_rejected_and_revision_requested_block(sessions, monkeypatch, kind, status) -> None:
    await _file(kind, sessions, monkeypatch, "a")
    await _set_status(sessions, status)

    await _file(kind, sessions, monkeypatch, "a")

    assert len(await _rows(sessions)) == (1 if status in _STANDING else 2)


@pytest.mark.parametrize("status", [ApprovalStatus.REJECTED, ApprovalStatus.REVISION_REQUESTED])
async def test_an_admin_re_raise_passes_a_denied_secret_group(sessions, monkeypatch, status) -> None:
    await _file("secret_duplicate", sessions, monkeypatch, "a")
    await _set_status(sessions, status)

    await _file("secret_duplicate", sessions, monkeypatch, "a", re_raise=True)
    await _file("secret_duplicate", sessions, monkeypatch, "a", re_raise=True)  # the new pending one blocks

    assert len(await _rows(sessions)) == 2


@pytest.mark.parametrize("kind", [k for k in _SHAPES if k != "secret_duplicate"])  # its title is fixed text
async def test_an_over_long_title_is_cut_to_the_column(sessions, monkeypatch, kind) -> None:
    await _file(kind, sessions, monkeypatch, "x" * 400 if kind == "category" else "a", name="y" * 400)

    (row,) = await _rows(sessions)
    assert len(row.title) == Approval.title.type.length and row.title.endswith("\u2026")


async def _proposal_fields(kind: str, factory, monkeypatch, subject: str) -> dict:
    """What a concurrent proposer of *subject* would insert: file it for real, keep its fields, remove it."""
    await _file(kind, factory, monkeypatch, subject)
    (row,) = await _rows(factory)
    async with factory() as db:
        await db.execute(delete(Approval))
        await db.commit()
    columns = ("title", "approval_type", "status", "requested_by_agent", "context")
    return {column: getattr(row, column) for column in columns}


@pytest.mark.parametrize("kind", _SHAPES)
async def test_a_lost_race_leaves_one_proposal_and_keeps_the_other_work(sessions, monkeypatch, kind) -> None:
    winner = await _proposal_fields(kind, sessions, monkeypatch, "b")
    await _file(kind, sessions, monkeypatch, "kept")
    # The secret proposer checks each group just before filing it; the others check before their loop.
    race = _race(monkeypatch, winner, after=2 if kind == "secret_duplicate" else 1)
    subjects = ("a", "b") if kind not in ("run_record", "code_graph") else ("b",)

    await _file(kind, sessions, monkeypatch, *subjects)

    assert race["inserted"], "the concurrent insert never happened"
    contexts = [row.context for row in await _rows(sessions)]
    assert contexts.count(winner["context"]) == 1
    assert len(contexts) == 1 + len(subjects)
