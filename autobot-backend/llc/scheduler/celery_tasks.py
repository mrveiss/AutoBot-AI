# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Celery task registration surface for ``llc.scheduler`` (GH#12318, #19642).

``celery_app.autodiscover_tasks([... "llc.scheduler.celery_tasks"], related_name=None)`` imports only the
module it is given, so this module is what runs the ``@shared_task`` decorators of every scheduler task
module. It lives apart from the package ``__init__`` so that importing a plain submodule such as
``llc.scheduler.run_status`` (which initialises the package first) does not load celery.

Every module under ``llc/scheduler/`` that uses ``shared_task`` must be imported here;
``lazy_import_test`` fails if one is missing. Not named ``tasks.py``: a top-level ``tasks`` package exists.
"""

from .attachment_file_sweep import run_attachment_file_sweep
from .legacy_email_audit import run_legacy_email_audit
from .project_disposal_sweep import run_disposal_sweep
from .sprint_autoclose import run_daily_check
from .stalled_run_sweep import run_stalled_run_sweep
from .trigger_secret_audit import run_trigger_secret_audit
from .workspace_lease_sweep import run_workspace_lease_sweep

__all__ = [
    "run_attachment_file_sweep",
    "run_disposal_sweep",
    "run_stalled_run_sweep",
    "run_daily_check",
    "run_workspace_lease_sweep",
    "run_trigger_secret_audit",
    "run_legacy_email_audit",
]
