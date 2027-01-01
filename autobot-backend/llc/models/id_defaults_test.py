# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""New LLC rows get time-ordered ids; rows with v4 ids keep working (#15941)."""

import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from llc.models.ai_line import LLCAiLine
from llc.models.api_key import LLCApiKey
from llc.models.budget import LLCAgentBudget
from llc.models.company_ceo import LLCCompanyCEO
from llc.models.company_os import LLCProcess, LLCRoleSkill, LLCWorkflowNode, LLCWorkflowTransition
from llc.models.company_os_cost import CompanyOsCostEvent
from llc.models.company_os_plan import CompanyOsWorkflowPlan
from llc.models.company_tool import LLCCompanyTool
from llc.models.contact import LLCContact
from llc.models.goal import LLCGoal
from llc.models.reporting_line import LLCReportingLine
from llc.models.role_assignment import LLCRoleAssignment
from llc.models.role_credential import LLCRoleCredential
from llc.models.role_rate import LLCRoleRate
from llc.models.role_tool import LLCRoleTool
from llc.models.role_workflow import LLCRoleWorkflow
from llc.models.secret import LLCSecret
from llc.models.sprint import LLCPortfolio, LLCProgram, LLCProject, LLCSprint

_MODELS = [
    CompanyOsCostEvent,
    CompanyOsWorkflowPlan,
    LLCAgentBudget,
    LLCAiLine,
    LLCApiKey,
    LLCCompanyCEO,
    LLCCompanyTool,
    LLCContact,
    LLCGoal,
    LLCPortfolio,
    LLCProcess,
    LLCProgram,
    LLCProject,
    LLCReportingLine,
    LLCRoleAssignment,
    LLCRoleCredential,
    LLCRoleRate,
    LLCRoleSkill,
    LLCRoleTool,
    LLCRoleWorkflow,
    LLCSecret,
    LLCSprint,
    LLCWorkflowNode,
    LLCWorkflowTransition,
]


@pytest.mark.parametrize("model", _MODELS, ids=lambda model: model.__name__)
def test_the_primary_key_default_is_time_ordered(model):
    default = model.__table__.c.id.default

    assert default is not None, "only the database would mint the id"
    assert default.arg(None).version == 7


def test_old_v4_rows_and_new_v7_rows_share_one_column():
    engine = sa.create_engine("sqlite://")  # canonical: ignore py-adhoc-db-engine (test-local, in memory)
    LLCRoleCredential.__table__.create(engine)
    old_id = uuid.uuid4()
    scope = {"company_id": uuid.uuid4(), "role_id": uuid.uuid4()}

    with Session(engine) as session:
        session.add(LLCRoleCredential(id=old_id, secret_id=uuid.uuid4(), **scope))
        new = LLCRoleCredential(secret_id=uuid.uuid4(), **scope)
        session.add(new)
        session.commit()
        new_id = new.id

    with Session(engine) as session:
        stored = session.execute(sa.select(LLCRoleCredential.id)).scalars().all()

        assert {i.version for i in stored} == {4, 7}
        assert set(stored) == {old_id, new_id}
        assert session.get(LLCRoleCredential, old_id).id == old_id
        assert session.get(LLCRoleCredential, new_id).id == new_id
    engine.dispose()
