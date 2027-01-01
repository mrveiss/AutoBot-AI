# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A service built the way production builds it writes its audit row (#20101).

Before, ``LLCServiceBase`` defaulted ``activity_log`` to ``None`` and each service guarded its
write with ``if self.activity_log``, so ``GoalService()`` (what every route and tool builds)
recorded nothing and nothing failed. Each test below builds the service with NO log, the way
the routes do, runs the action against a real (in-memory) database and reads the row back.
Nothing here injects a log, because a test that supplies the collaborator no caller supplies
proves the configuration that does not occur (#15931).
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import AsyncIterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from llc.models.activity import LLCActivityLog
from llc.models.api_key import LLCApiKey
from llc.models.company import CompanyCreate
from llc.models.enums import RoutineProduces, WorkItemRelationType, WorkItemType, WorkProductType
from llc.models.goal import GoalLevel
from llc.models.label import LLCLabel
from llc.models.routine import LLCRoutine, LLCRoutineRun
from llc.models.secret import LLCSecret
from llc.models.sprint import LLCSprint
from llc.services.actor import ActivityRecordError
from llc.services.api_key import ApiKeyService
from llc.services.backlog import BacklogService
from llc.services.budget import BudgetService, limit_snapshot
from llc.services.company import CompanyService
from llc.services.goal import GoalService
from llc.services.handoff import HandoffService
from llc.services.label_service import LLCLabelService
from llc.services.portability import PortabilityService
from llc.services.reporting_line import Holder, ReportingLineService
from llc.services.review_gate import ReviewGatePolicyService
from llc.services.routine_service import RoutineService
from llc.services.secret import SecretService
from llc.services.work_item_relations import WorkItemRelationService
from llc.services.work_item_service import WorkItemService
from llc.services.work_product_service import WorkProductService
from llc.services.workflow import WorkflowService
from llc.tests import _e2e_harness as harness
from models.workflow import Workflow
from user_management.models.base import Base

pytestmark = pytest.mark.asyncio

_EXPORT_ARTIFACTS_DDL = (
    "CREATE TABLE llc_export_artifacts (id CHAR(32) PRIMARY KEY, company_id CHAR(32) NOT NULL, "
    "type VARCHAR(32) NOT NULL DEFAULT 'export_artifact', export_kind VARCHAR(32) NOT NULL, "
    "schema_version VARCHAR(16) NOT NULL DEFAULT '1.0', storage_path TEXT NOT NULL, "
    "created_by VARCHAR(255) NOT NULL DEFAULT 'system', created_at DATETIME DEFAULT CURRENT_TIMESTAMP, "
    "updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)"
)
SECRET_VALUE = "s3cr3t-value-that-must-never-reach-an-audit-row"  # pragma: allowlist secret
USER = str(uuid.uuid4())


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):  # noqa: ANN001, ANN202
    """No Redis: the pub/sub fan-out is best-effort and is not what these tests are about."""
    monkeypatch.setenv("LLC_SECRET_MASTER_KEY", "test-master-key-20101")
    no_redis = AsyncMock(return_value=None)
    monkeypatch.setattr("llc.services.activity_log.get_async_redis_client", no_redis)
    monkeypatch.setattr("llc.services.work_item_service.get_async_redis_client", no_redis)
    monkeypatch.setattr("autobot_shared.redis_client.get_async_redis_client", no_redis)  # routine delete
    with patch("live_event_manager.publish_live_event", AsyncMock()):
        yield


@pytest_asyncio.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(  # canonical: ignore py-adhoc-db-engine (test-local engine)
        "sqlite+aiosqlite:///:memory:"
    )
    await harness.create_loop_schema(engine)
    extra = [LLCSecret.__table__, LLCLabel.__table__, LLCSprint.__table__, Workflow.__table__]
    extra += [LLCApiKey.__table__, LLCRoutine.__table__, LLCRoutineRun.__table__]
    for table in extra:
        harness._scrub_pg_server_defaults(table)
        harness._rebind_enums_by_value(table)
        harness._clientside_timestamps(table)
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=extra))
        # The model declares its company index twice (column and __table_args__), which SQLite refuses.
        await conn.execute(sa.text(_EXPORT_ARTIFACTS_DDL))
    factory = async_sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local factory)
        engine, expire_on_commit=False, class_=AsyncSession
    )
    async with factory() as s:
        yield s
    await engine.dispose()


async def _rows(session: AsyncSession) -> list[LLCActivityLog]:
    return list((await session.execute(sa.select(LLCActivityLog).order_by(LLCActivityLog.occurred_at))).scalars())


async def _item(session: AsyncSession, company: str, title: str):  # noqa: ANN202
    project_id = await harness.seed_project(session, company)  # every work item has a project (#18978)
    item = await WorkItemService().create(
        session, company_id=company, type=WorkItemType.TASK, title=title, project_id=project_id
    )
    await session.commit()
    return item


async def test_creating_a_goal_writes_a_row_naming_the_user(session):  # noqa: ANN001
    company = str(uuid.uuid4())
    goal = await GoalService().create(session, company, "Ship", GoalLevel.VISION, actor_user_id=USER)
    await session.commit()
    (row,) = await _rows(session)
    assert (row.action, row.entity_type, row.entity_id) == ("goal.created", "llc_goal", goal.id)
    assert (row.actor_type, str(row.actor_user_id), str(row.company_id)) == ("user", USER, company)


async def test_a_goal_made_with_no_actor_is_the_systems_act_not_a_guessed_user(session):  # noqa: ANN001
    await GoalService().create(session, str(uuid.uuid4()), "Ship", GoalLevel.VISION)
    await session.commit()
    (row,) = await _rows(session)
    assert (row.actor_type, row.actor_user_id, row.actor_agent_id) == ("system", None, None)


async def test_setting_a_secret_writes_a_row_that_never_holds_the_value(session):  # noqa: ANN001
    company = str(uuid.uuid4())
    secret = await SecretService().set(session, company, "api-token", SECRET_VALUE, actor=USER)
    await session.commit()
    (row,) = await _rows(session)
    assert (row.action, row.entity_id, str(row.actor_user_id)) == ("secret.set", secret.id, USER)
    stored = repr((row.before_state, row.after_state, row.log_metadata))
    assert SECRET_VALUE not in stored and "api-token" in stored


async def test_assigning_a_label_writes_a_row(session):  # noqa: ANN001
    company = str(uuid.uuid4())
    item = await _item(session, company, "t")
    label = LLCLabel(id=uuid.uuid4(), company_id=uuid.UUID(company), name="bug", color="#ff0000")
    session.add(label)
    await session.commit()
    await LLCLabelService().assign_labels(session, str(item.id), [str(label.id)], actor_user_id=USER)
    await session.commit()
    rows = [r for r in await _rows(session) if r.after_state.get("labels_assigned")]
    assert [(r.entity_id, str(r.actor_user_id)) for r in rows] == [(item.id, USER)]


async def test_changing_a_relation_writes_one_row_not_one_per_mirror(session):  # noqa: ANN001
    company = str(uuid.uuid4())
    a, b = await _item(session, company, "a"), await _item(session, company, "b")
    await WorkItemRelationService().add(
        session,
        company_id=company,
        source_id=str(a.id),
        target_id=str(b.id),
        relation_type=WorkItemRelationType.BLOCKS,
        created_by_user_id=USER,
    )
    await session.commit()
    rows = [r for r in await _rows(session) if r.action == "work_item.relation_added"]
    assert [(r.entity_id, str(r.actor_user_id)) for r in rows] == [(a.id, USER)]


async def test_claiming_a_work_item_writes_a_row_naming_the_claimer(session):  # noqa: ANN001
    company = str(uuid.uuid4())
    item = await _item(session, company, "t")
    await WorkItemService().claim_human(session, str(item.id), USER, company)
    await session.commit()
    rows = [r for r in await _rows(session) if r.action == "work_item.assigned"]
    assert [(r.entity_id, r.actor_type, str(r.actor_user_id)) for r in rows] == [(item.id, "user", USER)]


async def test_a_failed_audit_write_fails_the_goal_and_nothing_is_kept(session):  # noqa: ANN001
    service = GoalService()
    service.activity_log.record = AsyncMock(side_effect=sa.exc.OperationalError("insert", {}, Exception("disk full")))
    with pytest.raises(sa.exc.OperationalError):
        await service.create(session, str(uuid.uuid4()), "Ship", GoalLevel.VISION, actor_user_id=USER)
    await session.rollback()
    assert (await session.execute(sa.text("SELECT count(*) FROM llc_goals"))).scalar_one() == 0


async def test_a_failed_audit_write_fails_the_claim_as_an_activity_record_error(session):  # noqa: ANN001
    company = str(uuid.uuid4())
    item = await _item(session, company, "t")
    service = WorkItemService()
    service.activity_log.record = AsyncMock(side_effect=RuntimeError("audit store down"))
    with pytest.raises(ActivityRecordError, match="audit store down"):
        await service.claim_human(session, str(item.id), USER, company)
    await session.rollback()
    await session.refresh(item)
    assert item.assignee_user_id is None, "the claim survived its failed audit write"


async def test_an_unparseable_company_fails_the_write_instead_of_skipping_it(session):  # noqa: ANN001
    with pytest.raises(ActivityRecordError, match="company_id"):
        await GoalService().activity_log.record(
            session, "not-a-uuid", "system", None, "goal.created", "x", str(uuid.uuid4())
        )


async def test_a_failing_publish_does_not_fail_the_write(session):  # noqa: ANN001
    redis = MagicMock()
    redis.publish = AsyncMock(side_effect=ConnectionError("redis down"))
    with patch("llc.services.activity_log.get_async_redis_client", AsyncMock(return_value=redis)):
        await GoalService().create(session, str(uuid.uuid4()), "Ship", GoalLevel.VISION, actor_user_id=USER)
    await session.commit()
    assert len(await _rows(session)) == 1


async def test_clearing_a_reporting_line_writes_a_row_keyed_by_a_real_uuid(session):  # noqa: ANN001
    """The row's entity id used to be ``"user:<uuid>"``, which ``record`` rejects as not a UUID."""
    company, subject = uuid.uuid4(), Holder("user", uuid.uuid4())
    manager = Holder("user", uuid.uuid4())
    service = ReportingLineService()
    with (
        patch("llc.services.reporting_line.require_company_admin", AsyncMock()),
        patch.object(ReportingLineService, "_require_in_company", AsyncMock()),
        patch.object(ReportingLineService, "_would_cycle", AsyncMock(return_value=False)),
    ):
        await service.set_line(
            session, company_id=company, subject=subject, manager=manager, actor_user_id=uuid.UUID(USER)
        )
        assert await service.clear_line(session, company_id=company, subject=subject, actor_user_id=uuid.UUID(USER))
    await session.commit()
    assert [r.action for r in await _rows(session)] == ["reporting_line.set", "reporting_line.cleared"]


async def test_a_workflow_is_audited_under_its_row_id_not_its_free_text_name(session):  # noqa: ANN001
    """``workflow_id`` is free text (``"wf-1"``); the audit table keys on a UUID, so the row's id is used."""
    company, service = uuid.uuid4(), WorkflowService()
    workflow = await service.create(session, company, "wf-1", name="Release", actor=uuid.UUID(USER))
    await service.update_status(session, company, "wf-1", "running", actor=uuid.UUID(USER))
    assert await service.delete(session, company, "wf-1", actor=uuid.UUID(USER))
    await session.commit()
    rows = await _rows(session)
    assert [r.action for r in rows] == ["workflow.created", "workflow.updated", "workflow.deleted"]
    assert {r.entity_id for r in rows} == {workflow.id}
    assert all(r.after_state["workflow_id"] == "wf-1" for r in rows)


async def test_exporting_a_company_is_audited_with_who_exported_it(session):  # noqa: ANN001
    company = uuid.uuid4()
    await PortabilityService(session)._persist(company, "template", {"agents": []}, USER)
    await session.commit()
    (row,) = await _rows(session)
    assert (row.action, row.entity_id, str(row.actor_user_id)) == ("company.export_template", company, USER)
    assert "agents" not in repr(row.after_state), "the exported payload must not be copied into the audit row"


async def test_a_failed_audit_write_fails_a_human_to_agent_handoff(session):  # noqa: ANN001
    service = HandoffService()
    service.activity_log.record = AsyncMock(side_effect=RuntimeError("audit store down"))
    with pytest.raises(ActivityRecordError, match="audit store down"):
        await service._record_h2a_activity(session, str(uuid.uuid4()), USER, str(uuid.uuid4()), str(uuid.uuid4()))


AGENT = str(uuid.uuid4())


async def _only(session: AsyncSession, action: str) -> LLCActivityLog:
    (row,) = [r for r in await _rows(session) if r.action == action]
    return row


async def test_issuing_an_api_key_writes_a_row_naming_the_user_and_never_the_key(session):  # noqa: ANN001
    company = str(uuid.uuid4())
    record, plaintext = await ApiKeyService().issue_key(session, AGENT, company, "ci", actor_user_id=USER)
    row = await _only(session, "api_key.issued")
    assert (row.entity_type, row.entity_id, row.actor_type, str(row.actor_user_id)) == (
        "llc_api_key",
        record.id,
        "user",
        USER,
    )
    assert plaintext not in repr((row.before_state, row.after_state, row.log_metadata))


async def test_revoking_an_api_key_writes_a_row_naming_the_agent(session):  # noqa: ANN001
    company = str(uuid.uuid4())
    record, _ = await ApiKeyService().issue_key(session, AGENT, company, "run")
    await ApiKeyService().revoke_key(session, AGENT, record.id, company_id=company, actor_agent_id=AGENT)
    row = await _only(session, "api_key.revoked")
    assert (row.entity_id, row.actor_type, str(row.actor_agent_id)) == (record.id, "agent", AGENT)
    assert (await _only(session, "api_key.issued")).actor_type == "system"


async def test_a_failed_audit_write_fails_issuing_a_key_and_nothing_is_kept(session):  # noqa: ANN001
    service = ApiKeyService()
    service.activity_log.record = AsyncMock(side_effect=RuntimeError("audit store down"))
    with pytest.raises(ActivityRecordError, match="audit store down"):
        await service.issue_key(session, AGENT, str(uuid.uuid4()), "ci", actor_user_id=USER)
    await session.rollback()
    assert (await session.execute(sa.select(sa.func.count()).select_from(LLCApiKey))).scalar_one() == 0


async def _routine(session: AsyncSession, company: uuid.UUID) -> LLCRoutine:
    routine = await RoutineService().create(
        session,
        company,
        "nightly",
        "0 0 * * *",
        RoutineProduces.NEW_WORK_ITEM,
        {},
        env={"K": "plaintext-env"},
        actor_user_id=USER,
    )
    await session.commit()
    return routine


async def test_creating_a_routine_writes_a_row_that_never_holds_its_env(session):  # noqa: ANN001
    company = uuid.uuid4()
    routine = await _routine(session, company)
    row = await _only(session, "routine.created")
    assert (row.entity_type, row.entity_id, str(row.actor_user_id)) == ("llc_routine", routine.id, USER)
    assert "plaintext-env" not in repr((row.before_state, row.after_state, row.log_metadata))


async def test_updating_a_routine_writes_a_row_naming_the_changed_fields(session):  # noqa: ANN001
    routine = await _routine(session, uuid.uuid4())
    await RoutineService().update(session, routine.id, actor_user_id=USER, cron_schedule="5 0 * * *")
    row = await _only(session, "routine.updated")
    assert (row.entity_id, str(row.actor_user_id), row.after_state["changed_fields"]) == (
        routine.id,
        USER,
        ["cron_schedule"],
    )


async def test_archiving_a_routine_writes_a_row(session):  # noqa: ANN001
    routine = await _routine(session, uuid.uuid4())
    await RoutineService().delete(session, routine.id, actor_user_id=USER)
    row = await _only(session, "routine.archived")
    assert (row.entity_id, row.actor_type, str(row.actor_user_id)) == (routine.id, "user", USER)


async def test_recording_a_routine_run_writes_a_row_as_the_systems_act(session):  # noqa: ANN001
    routine = await _routine(session, uuid.uuid4())
    run = await RoutineService().record_run(session, routine.id, status="queued")
    row = await _only(session, "routine.run_recorded")
    assert (row.entity_id, row.actor_type, row.after_state["run_id"]) == (routine.id, "system", str(run.id))


async def test_creating_a_review_gate_policy_writes_a_row(session):  # noqa: ANN001
    company = str(uuid.uuid4())
    policy = await ReviewGatePolicyService().create_policy(
        session, company, WorkItemType.BUG, requires_human_review=True, actor_user_id=USER
    )
    row = await _only(session, "review_gate_policy.created")
    assert (row.entity_id, row.actor_type, str(row.actor_user_id)) == (policy.id, "user", USER)
    assert row.after_state["item_type"] == "bug"


async def test_updating_a_review_gate_policy_writes_a_row(session):  # noqa: ANN001
    service, company = ReviewGatePolicyService(), str(uuid.uuid4())
    policy = await service.create_policy(session, company, WorkItemType.BUG)
    await service.update_policy(session, str(policy.id), requires_human_review=True, actor_user_id=USER)
    row = await _only(session, "review_gate_policy.updated")
    assert (row.entity_id, str(row.actor_user_id), row.after_state["requires_human_review"]) == (policy.id, USER, True)


async def test_deleting_a_review_gate_policy_writes_a_row_and_a_missing_one_writes_none(session):  # noqa: ANN001
    service, company = ReviewGatePolicyService(), str(uuid.uuid4())
    policy = await service.create_policy(session, company, WorkItemType.BUG)
    assert await service.delete_policy(session, str(policy.id), actor_user_id=USER)
    assert not await service.delete_policy(session, str(uuid.uuid4()), actor_user_id=USER)
    row = await _only(session, "review_gate_policy.deleted")
    assert (row.entity_id, str(row.actor_user_id)) == (policy.id, USER)


async def test_seeding_review_gate_defaults_writes_a_row_per_policy_created(session):  # noqa: ANN001
    created = await ReviewGatePolicyService().seed_defaults(session, str(uuid.uuid4()), actor_user_id=USER)
    rows = [r for r in await _rows(session) if r.action == "review_gate_policy.created"]
    assert {r.entity_id for r in rows} == {p.id for p in created}
    assert {str(r.actor_user_id) for r in rows} == {USER}


async def test_creating_a_work_product_writes_a_row_naming_the_agent(session):  # noqa: ANN001
    company = str(uuid.uuid4())
    item = await _item(session, company, "t")
    product = await WorkProductService().create(
        session, company, str(item.id), WorkProductType.REPORT, "Report", actor_agent_id=AGENT
    )
    await session.commit()
    row = await _only(session, "work_product.created")
    assert (row.entity_type, row.entity_id, row.actor_type, str(row.actor_agent_id)) == (
        "llc_work_product",
        product.id,
        "agent",
        AGENT,
    )


async def _sprint(session: AsyncSession, company: str) -> str:
    """A sprint of *company*: a bulk assignment names only one of its own (#23960)."""
    project_id = await harness.seed_project(session, company)
    sprint = LLCSprint(
        id=uuid.uuid4(),
        company_id=uuid.UUID(company),
        project_id=uuid.UUID(str(project_id)),
        name="S",
        status="planning",
    )
    session.add(sprint)
    await session.commit()
    return str(sprint.id)


async def test_assigning_backlog_items_to_a_sprint_writes_a_row_naming_the_user(session):  # noqa: ANN001
    company = str(uuid.uuid4())
    sprint = await _sprint(session, company)
    item = await _item(session, company, "t")
    updated = await BacklogService().bulk_assign_sprint(session, company, [str(item.id)], sprint, actor_user_id=USER)
    row = await _only(session, "sprint.item_added")
    assert (updated, row.entity_id, str(row.actor_user_id)) == (1, uuid.UUID(sprint), USER)
    assert row.after_state["work_item_ids"] == [str(item.id)]


async def test_assigning_to_a_sprint_audits_only_the_items_the_update_matched(session):  # noqa: ANN001
    company = str(uuid.uuid4())
    sprint = await _sprint(session, company)
    item = await _item(session, company, "t")
    foreign, missing = str(uuid.uuid4()), str(uuid.uuid4())
    ids = [str(item.id), str(item.id), foreign, missing]
    updated = await BacklogService().bulk_assign_sprint(session, company, ids, sprint, actor_user_id=USER)
    row = await _only(session, "sprint.item_added")
    assert (updated, row.after_state["work_item_ids"], row.after_state["updated"]) == (1, [str(item.id)], 1)


async def test_reordering_the_backlog_writes_a_row_naming_the_user(session):  # noqa: ANN001
    company = str(uuid.uuid4())
    item = await _item(session, company, "t")
    result = await BacklogService().bulk_reorder(session, company, [str(item.id)], actor_user_id=USER)
    row = await _only(session, "backlog.reordered")
    assert (result["updated"], row.entity_type, str(row.actor_user_id)) == (1, "llc_backlog", USER)
    assert row.after_state["ordered_ids"] == [str(item.id)]


async def test_creating_a_company_writes_a_row_naming_the_user(session):  # noqa: ANN001
    org = await CompanyService(session).create(CompanyCreate(name="Acme", slug="acme"), actor_user_id=USER)
    await session.commit()
    (row,) = [r for r in await _rows(session) if r.action == "company.created"]
    assert (row.entity_id, row.actor_type, str(row.actor_user_id), str(row.company_id)) == (
        org.id,
        "user",
        USER,
        str(org.id),
    )


async def test_a_failed_audit_write_fails_the_company_create(session):  # noqa: ANN001
    service = CompanyService(session)
    service.activity_log.record = AsyncMock(side_effect=RuntimeError("audit store down"))
    with pytest.raises(ActivityRecordError, match="audit store down"):
        await service.create(CompanyCreate(name="Acme", slug="acme"), actor_user_id=USER)
    await session.rollback()
    assert (await session.execute(sa.text("SELECT count(*) FROM organizations"))).scalar_one() == 0


async def test_provisioning_a_budget_writes_a_row_naming_the_user(session):  # noqa: ANN001
    company = str(uuid.uuid4())
    row, created = await BudgetService().provision_budget(session, "agent-a", company, actor_user_id=USER)
    await session.commit()
    (log,) = [r for r in await _rows(session) if r.action == "budget.provisioned"]
    assert created and (log.entity_id, log.actor_type, str(log.actor_user_id)) == (row.id, "user", USER)


async def test_a_budget_provisioned_with_no_actor_is_the_systems_act(session):  # noqa: ANN001
    await BudgetService().provision_budget(session, "agent-a", str(uuid.uuid4()))
    await session.commit()
    (log,) = [r for r in await _rows(session) if r.action == "budget.provisioned"]
    assert (log.actor_type, log.actor_user_id) == ("system", None)


async def test_changing_a_budget_limit_writes_a_row_with_before_and_after(session):  # noqa: ANN001
    company = str(uuid.uuid4())
    service = BudgetService()
    row, _ = await service.provision_budget(session, "agent-a", company, Decimal("10"))
    before = limit_snapshot(row)
    row.budget_limit = Decimal("25")
    await service.audit_limit_update(session, row, before, USER)
    await session.commit()
    (log,) = [r for r in await _rows(session) if r.action == "budget.limit_updated"]
    assert str(log.actor_user_id) == USER
    assert Decimal(log.before_state["budget_limit"]) == Decimal("10")
    assert Decimal(log.after_state["budget_limit"]) == Decimal("25")


async def test_a_threshold_only_change_differs_between_the_budget_snapshots(session):  # noqa: ANN001
    row, _ = await BudgetService().provision_budget(session, "agent-a", str(uuid.uuid4()), Decimal("10"))
    before = limit_snapshot(row)
    row.alert_threshold = 0.9
    assert (before["alert_threshold"], limit_snapshot(row)["alert_threshold"]) == ("0.8", "0.9")


async def test_a_failed_audit_write_fails_the_budget_provision(session):  # noqa: ANN001
    service = BudgetService()
    service.activity_log.record = AsyncMock(side_effect=RuntimeError("audit store down"))
    with pytest.raises(ActivityRecordError, match="audit store down"):
        await service.provision_budget(session, "agent-a", str(uuid.uuid4()), actor_user_id=USER)
