# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Spend-recording hook for the LLM call sites that sit below ``services`` (#19650).

``autobot_shared`` and ``llm_shared`` cannot import ``services.llm_usage_recording``
(the layering runs the other way), yet two sites call a provider directly:
``ComplexityRouter.route_with_escalation`` and ``_call_verifier_once``. Both
recorded nothing. The backend registers the canonical recorder here at startup
(``initialization.background_workers.wire_llm_spend_recorder``) and those sites
call :func:`report_spend` once the provider has answered.

**An unregistered hook is loud, once per site.** A process that never wires the
recorder (a script, a worker) would otherwise lose spend with no sign, which is
the defect this module closes. The warning is per site, not one for the whole
process: a second site that forgets the hook is a separate omission and a single
global flag would hide it behind the first.

**A failing hook never loses the answer.** The provider call already succeeded
and its response is in hand; recording is best-effort with respect to the
caller, as in ``record_response_usage``. The failure is logged with a traceback
at error level, never swallowed.

**A hung recorder never holds the caller (#20482).** The recording runs as a retained background task
(``fire_and_forget``) and the caller waits for it at most ``SPEND_RECORD_TIMEOUT_SECONDS`` (the same registered bound
the stream path uses). Past it the overrun is logged and the caller proceeds; the task keeps running, so a merely slow
recorder still records and a failing one is logged with its traceback. A recorder that never returns is cancelled at
``SPEND_RECORD_HARD_FACTOR`` times the bound and logged at error level as lost spend, so no task is retained forever.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.env_utils import env_registered
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once, reset_log_once

logger = get_logger(__name__)

#: Seconds a caller waits for its spend to be recorded; the recording itself is not cancelled past it.
SPEND_RECORD_TIMEOUT_SECONDS: float = env_registered("AUTOBOT_LLM_SPEND_RECORD_TIMEOUT_SECONDS")

#: The recorder is cancelled at this multiple of the caller bound, so a recorder that never returns cannot leave a
#: retained task per call forever (``fire_and_forget`` has no cap). A fixed multiplier, not a tunable.
SPEND_RECORD_HARD_FACTOR: float = 6.0

#: ``hook(response, *, endpoint, metadata)`` -- records one finished call's usage.
SpendRecorder = Callable[..., Awaitable[None]]

_recorder: SpendRecorder | None = None


def register_spend_recorder(recorder: SpendRecorder | None) -> None:
    """Install the process-wide recorder; ``None`` unregisters it."""
    global _recorder
    _recorder = recorder


def spend_recorder_registered() -> bool:
    """Whether a recorder is installed."""
    return _recorder is not None


def _reset_for_tests() -> None:
    """Forget the recorder and the once-per-site warnings."""
    register_spend_recorder(None)
    reset_log_once(logger)


async def report_spend(response: Any, *, site: str, metadata: Dict[str, Any] | None = None) -> None:
    """Record ``response``'s usage through the registered recorder; never raises.

    ``site`` names the caller (also the ``endpoint`` the usage is attributed to).
    """
    recorder = _recorder
    if recorder is None:
        log_once(
            logger,
            logging.WARNING,
            site,
            "%s finished an LLM call but no spend recorder is registered; its spend is not recorded (#19650)",
            site,
        )
        return
    task = fire_and_forget(_record(recorder, response, site, metadata), name=f"spend-record-{site}")
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=SPEND_RECORD_TIMEOUT_SECONDS)
    except TimeoutError:
        logger.warning(
            "Spend recorder for %s still running after %.1fs; the caller proceeds, the recording continues (#20482)",
            site,
            SPEND_RECORD_TIMEOUT_SECONDS,
        )


async def _record(recorder: SpendRecorder, response: Any, site: str, metadata: Dict[str, Any] | None) -> None:
    """Run the recorder under a hard deadline; a failure or expiry is logged, never raised."""
    hard_deadline = SPEND_RECORD_TIMEOUT_SECONDS * SPEND_RECORD_HARD_FACTOR
    try:
        async with asyncio.timeout(hard_deadline) as deadline:
            await recorder(response, endpoint=site, metadata=metadata)
    except TimeoutError:
        if deadline.expired():
            logger.error(
                "Spend lost for %s: the recorder did not finish within %.1fs and was cancelled (#20482)",
                site,
                hard_deadline,
            )
        else:
            logger.exception("Spend recorder failed for %s; the call's result is returned unrecorded", site)
    except Exception:
        logger.exception("Spend recorder failed for %s; the call's result is returned unrecorded", site)
