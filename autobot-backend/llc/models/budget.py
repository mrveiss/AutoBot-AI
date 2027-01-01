# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLC per-agent budget model (GH#8215, GH#8997)."""

import uuid
from decimal import Decimal

from sqlalchemy import BigInteger, Float, Numeric, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from autobot_shared.ids import time_ordered_id
from llc.models.enums import BudgetMode
from user_management.models.base import Base

#: The most ``LLCAgentBudget.token_limit`` (a signed BigInteger) can store.
TOKEN_LIMIT_MAX = 2**63 - 1
#: The least a token limit may be on a NEW write (#20930). NULL means no token limit. A legacy STORED 0 means
#: BLOCKED (owner decision): every enforcement path reads it through ``token_limit_blocks``. New writes must be
#: >= 1; block a new agent by pausing it. No data rewrite.
TOKEN_LIMIT_MIN = 1


def token_limit_blocks(spent: int, limit: int | None) -> bool:
    """Whether a token limit stops an agent: NULL never, a stored ``<= 0`` always, otherwise once over it."""
    if limit is None:
        return False
    return limit <= 0 or spent > limit


#: The one home of the budget soft-warning ratio (#22824): the watchdog's warning event and the health probe's
#: ``budget_warning`` grade both read it. Decimal, not float: the probe binds it to a CAST AS NUMERIC, and a float 0.80
#: makes an exactly-80% row (800/1000) miss the >= comparison.
BUDGET_SOFT_WARNING_RATIO = Decimal("0.80")

#: The one home of the per-budget alert-threshold default (#22824): the column default and the lazily created
#: budget row both read it. Float because ``alert_threshold`` is a Float column.
DEFAULT_BUDGET_ALERT_THRESHOLD = 0.8

#: SQL twin of enforcement (#22824) over an ``llc_agent_budgets`` row aliased ``b``: "this budget is used up".
#: Tokens mode with a token limit mirrors ``token_limit_blocks`` (``limit <= 0`` or ``spent > limit``); every other
#: row mirrors the dollar rule ``LLCAgentBudget.is_over_limit`` (``budget_spent > budget_limit``). Change both together.
BUDGET_EXHAUSTED_SQL = """(CASE WHEN b.budget_mode = 'tokens' AND b.token_limit IS NOT NULL
                     THEN (b.token_limit <= 0 OR b.tokens_spent > b.token_limit)
                     ELSE b.budget_spent > b.budget_limit END)"""


class LLCAgentBudget(Base):
    """Per-agent spend tracking with hard-stop and alert threshold.

    Supports two budget modes (GH#8997):
    - DOLLARS: track spend in USD using budget_limit/budget_spent (Numeric)
    - TOKENS: track spend in token counts using token_limit/tokens_spent (BigInteger)

    budget_limit and budget_spent use Numeric(15,6) — not Float — so that
    decimal arithmetic is exact (Float loses precision at ~7 sig figs).
    """

    __tablename__ = "llc_agent_budgets"
    __table_args__ = (UniqueConstraint("company_id", "agent_id", name="uq_llc_agent_budgets_company_id_agent_id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=time_ordered_id)
    company_id: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    #: Per-company slug. NOT globally unique (#15812): global uniqueness made
    #: "is this slug taken?" answerable across the tenant boundary, and the slug
    #: is a company-local name in the first place. Every lookup must therefore
    #: carry company_id — see ``llc/services/budget.py::_for_agent``.
    agent_id: Mapped[str] = mapped_column(String(255), index=True, nullable=False)

    # Budget mode (GH#8997)
    budget_mode: Mapped[str] = mapped_column(String(32), nullable=False, default=BudgetMode.DOLLARS.value)

    # Dollar-based budget (original GH#8215)
    budget_limit: Mapped[Decimal] = mapped_column(Numeric(15, 6), nullable=False)
    budget_spent: Mapped[Decimal] = mapped_column(Numeric(15, 6), nullable=False, default=Decimal("0"))

    # Token-based budget (GH#8997)
    token_limit: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    tokens_spent: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)

    alert_threshold: Mapped[float] = mapped_column(Float, nullable=False, default=DEFAULT_BUDGET_ALERT_THRESHOLD)
