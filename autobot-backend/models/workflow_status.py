# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The lifecycle of a workflow definition (#14210).

In the base since #23861. It has a module of its own, with no table: importing it must not register
the ``workflows`` table with the ORM metadata, which ``models.workflow`` does.
"""

from enum import Enum


class WorkflowStatus(str, Enum):
    """Lifecycle of a workflow *definition* (#14210).

    A new axis, not a duplicate of an existing one — a run status describes a
    single *execution*, while a workflow definition can sit ``PLANNED`` having
    never run, or stay ``RUNNING`` across many runs. #14263 is the umbrella for
    telling a genuine axis apart from a fork; this is the former, and it is
    deliberately small so it does not grow into a second run vocabulary.

    Before this existed ``Workflow.status`` was a bare ``String(50)`` that the
    Redis backfill populated from ``current_step`` — i.e. a *step name* stored in
    a *status* column. That is the same untyped-discriminator defect as #13937,
    whose cost was #13954: a Kanban swimlane filtering on a value the backend
    never wrote, which matched nothing for months.
    """

    PLANNED = "planned"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
