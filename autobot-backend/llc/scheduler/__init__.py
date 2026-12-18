# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""LLC scheduler package.

Split import policy (#13332) — read this before adding an import here.

This package has two kinds of member and they must be imported differently:

1. **Celery task modules — registered by ``llc.scheduler.celery_tasks`` (GH#12318, #19642).**
   ``celery_app.autodiscover_tasks([... "llc.scheduler.celery_tasks"], related_name=None)``
   imports only that module, whose eager imports run every ``@shared_task``
   decorator.  They are NOT imported here: each task module imports celery, so
   importing them from this ``__init__`` made ``import llc.scheduler.run_status``
   load celery.  The task names stay reachable as package attributes through
   PEP 562.  Dropping an import from ``celery_tasks`` unregisters a beat job
   (the worker logs "Received unregistered task of type ..." and drops it);
   ``celery_beat_registration_test`` and ``lazy_import_test`` fail if one goes.

2. **Everything else — LAZY (PEP 562), as ``llc.services`` already is (#13057).**
   ``BudgetWatchdog``/``LivenessMonitor``/``SessionCheckpointer`` drag in
   ``llc.services.*``, ``user_management.database`` and the SQLAlchemy model
   tree.  Python initialises a parent package before any submodule, so importing
   *only* ``llc.scheduler.base`` — three stdlib imports and one helper — used to
   pay for all of them.  Every call site in this repo already imports the
   concrete submodule directly (``from llc.scheduler.liveness_monitor import
   LivenessMonitor``), so nothing imports these names from the package today;
   the re-export contract is preserved regardless.

The task modules' cost is deliberate: ``sprint_autoclose`` still reaches ``user_management.database`` and
``utils.celery_reliability``, because ``@shared_task`` needs ``DeadLetterTask`` at decoration time.  What it no
longer reaches is the expensive tail — see ``sprint_autoclose``'s own note on deferring ``SprintAutoCloseService``
(``llc.kb.sprint_summarizer`` -> ``llm_shared.types``, which probes PyTorch/CUDA at import, and
``llc.kb.collections``).  That chain was the measured symptom in #13332.
"""

from typing import Any

__all__ = [
    "PollLoopScheduler",
    "BudgetWatchdog",
    "LivenessMonitor",
    "SessionCheckpointer",
    "run_attachment_file_sweep",
    "run_disposal_sweep",
    "run_stalled_run_sweep",
    "run_daily_check",
    "run_workspace_lease_sweep",
    "run_trigger_secret_audit",
    "run_legacy_email_audit",
]

# name -> submodule it lives in, so __getattr__ imports exactly one module.
_LAZY_ATTRS: dict[str, str] = {
    "PollLoopScheduler": "base",
    "BudgetWatchdog": "budget_watchdog",
    "LivenessMonitor": "liveness_monitor",
    "SessionCheckpointer": "session_checkpointer",
    "run_attachment_file_sweep": "attachment_file_sweep",
    "run_disposal_sweep": "project_disposal_sweep",
    "run_stalled_run_sweep": "stalled_run_sweep",
    "run_daily_check": "sprint_autoclose",
    "run_workspace_lease_sweep": "workspace_lease_sweep",
    "run_trigger_secret_audit": "trigger_secret_audit",  # nosec B105  # pragma: allowlist secret -- a module name
    "run_legacy_email_audit": "legacy_email_audit",
}


def __getattr__(name: str) -> Any:
    """PEP 562 lazy attribute resolution — one submodule import per name."""
    module_name = _LAZY_ATTRS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    import importlib

    module = importlib.import_module(f".{module_name}", __name__)
    value = getattr(module, name)
    globals()[name] = value  # cache: subsequent access skips __getattr__ entirely
    return value


def __dir__() -> list[str]:
    return sorted(__all__)
