# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Long-lived background workers started with the app (#4453, #17548).

Extracted from ``lifespan.py`` in #17548, which needed to add a worker to a file already
far past its recorded ceiling and had to find the room by splitting rather than raising.

What belongs here: a task that runs for the process's lifetime and is *started*, not
awaited. Each starter keeps its task on ``app.state`` — a task nobody holds a reference
to can be garbage-collected mid-flight, and the symptom of that is a worker that silently
stops rather than one that errors.

Each starter is also non-fatal: a background reconciler failing to start must not take the
backend down with it. It must, however, say so loudly, because the alternative is exactly
the #17548 defect — a worker that is not running and looks like one that is.
"""

import asyncio

from fastapi import FastAPI

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


async def start_doc_sync_queue_worker(app: FastAPI) -> None:
    """Start the persistent document sync queue worker (#4453).

    The worker drains :class:`DocumentSyncQueue` so re-indexing survives crashes, retries
    up to MAX_ATTEMPTS, and respects priority ordering.
    """
    try:
        from services.knowledge.sync_queue import SyncQueueWorker

        worker = SyncQueueWorker()
        task = asyncio.create_task(worker.run())
        app.state.doc_sync_queue_worker = worker
        app.state.doc_sync_queue_worker_task = task
        logger.info("✅ Doc Sync Queue: worker started")
    except Exception as e:  # noqa: BLE001
        logger.warning("Doc sync queue worker failed to start: %s", e)


async def start_vector_reconciler(app: FastAPI) -> None:
    """Start the KB vector reconciler (#17548).

    ``store_authority`` names ``background_vectorization`` as what rebuilds the ChromaDB
    projection of ``knowledge_facts``. The loop was complete and had no caller, so that
    half of the contract ran only when someone hit an endpoint — a vector lost between
    requests stayed lost, which is the drift #12733 recorded and ``vector_seen_at`` exists
    to measure.

    The knowledge base must already be on ``app.state``; this is ordered after
    ``_init_knowledge_base`` for that reason. Without it there is nothing to reconcile
    against, and starting anyway would produce a task that logs failures for ever.
    """
    kb = getattr(app.state, "knowledge_base", None)
    if kb is None:
        logger.warning("KB vector reconciler NOT started: no knowledge base on app.state (#17548)")
        return
    try:
        from background_vectorization import CHECK_INTERVAL_SECONDS, get_background_vectorizer

        vectorizer = get_background_vectorizer()
        task = asyncio.create_task(vectorizer.periodic_check(kb), name="kb-vector-reconciler")
        app.state.vector_reconciler_task = task
        logger.info("✅ KB Vector Reconciler: started, every %ds", CHECK_INTERVAL_SECONDS)
    except Exception as e:  # noqa: BLE001
        logger.warning("KB vector reconciler failed to start: %s", e)


def wire_llm_service(app: FastAPI) -> None:
    """Point ``app.state.llm_service`` at the process-wide LLMService (#18689).

    One instance per process: chat, the autonomous loop and every other
    ``app.state`` reader share the singleton's counters, active provider and
    tier router. Runs before any worker or request handler reads the attribute.
    """
    try:
        from services.llm_service import get_llm_service

        app.state.llm_service = get_llm_service()
    except Exception as e:  # noqa: BLE001 - a failed LLM service must not skip the other workers
        # Surfaced as 'degraded' by the chat health check; chat retries construction per request.
        app.state.llm_service_error = type(e).__name__
        logger.exception("LLM service NOT wired onto app.state; chat resolves it per request (#18689)")


def wire_llm_spend_recorder() -> None:
    """Register the canonical spend recorder for the shared-layer call sites (#19650).

    ``autobot_shared`` and ``llm_shared`` cannot import ``services``, so the
    router's Claude escalation and the pre-action verifier report spend through
    a hook, and this is the one place that installs it. Without it they warn
    once per site and record nothing.
    """
    try:
        from autobot_shared.spend_recording import register_spend_recorder
        from services.llm_usage_recording import record_response_usage

        register_spend_recorder(record_response_usage)
    except Exception:
        logger.exception("LLM spend recorder NOT registered; router escalation and verifier spend go unrecorded")


async def start_background_workers(app: FastAPI) -> None:
    """Wire the shared LLM service, then start every lifetime worker, in one call from the lifespan.

    One entry point rather than one line per worker: ``initialize_background_services``
    is at its length limit, so each new worker would otherwise have to buy its line by
    shortening something else — a pressure that eventually gets paid by not adding the
    worker at all, which is how #17548 happened.
    """
    wire_llm_service(app)
    wire_llm_spend_recorder()
    await start_doc_sync_queue_worker(app)
    await start_vector_reconciler(app)
    await start_telegram_poller(app)
    await start_schedule_reconciler(app)
    from services.approval_expiry_scheduler import start_approval_expiry_scheduler

    await start_approval_expiry_scheduler(app)
    from services.conversation_file_cleanup_scheduler import start_conversation_file_cleanup_scheduler

    await start_conversation_file_cleanup_scheduler(app)
    await adopt_chat_shares()
    start_skill_approval_copy(app)
    from initialization.code_graph_backfill import start_code_graph_backfill

    start_code_graph_backfill(app)  # #21010: refill the per-source graph
    from initialization.ivfpq_warmup import start_ivfpq_build

    start_ivfpq_build(app)  # #23426: the one place the IVFPQ indexes are built, paged and persisted
    start_realtime_call_sweeper(app)


def start_realtime_call_sweeper(app: FastAPI) -> None:
    """Start the loop that ends realtime voice calls at their time limit; every worker runs one."""
    try:
        from services.voice_realtime_calls import get_voice_realtime_calls

        app.state.realtime_call_sweeper_task = asyncio.create_task(
            get_voice_realtime_calls().run(), name="realtime-call-sweeper"
        )
    except Exception:
        logger.exception("Realtime call sweeper NOT started; calls are not ended at their time limit by this worker")


async def adopt_chat_shares() -> None:
    """Move pre-#18890 Redis-only chat shares into the durable table now, so none lapses before first use.

    Non-fatal: the same adoption runs lazily on the first share, unshare or Redis read-miss.
    """
    try:
        from autobot_shared.redis_client import get_redis_client
        from security.session_shares import adopt_redis_shares

        await adopt_redis_shares(await get_redis_client(async_client=True, database="main"))
    except Exception:
        logger.exception("Chat share adoption deferred to first use; old Redis-only shares keep their TTL until then")


def start_skill_approval_copy(app: FastAPI) -> None:
    """Run the copy of older skill approvals beside the start, which does not wait for it."""
    app.state.skill_approval_copy_task = asyncio.create_task(
        copy_skill_approvals_into_record(), name="skill-approval-copy"
    )


async def copy_skill_approvals_into_record() -> None:
    """Copy older pending skill approvals into the approval record (#13421).

    Non-fatal, and safe to repeat: a row that could not be copied is tried again at the next start.
    """
    try:
        from skills.approval_rows import copy_pending_skill_approvals

        await copy_pending_skill_approvals()
    except Exception:
        logger.exception("Pending skill approvals were not copied into the approval record; tried again next start")


async def start_schedule_reconciler(app: FastAPI) -> None:
    """Start the heartbeat-schedule reconcile loop (#20117).

    Independent of the pollers it repairs: it keeps running when ``RoutineScheduler``
    failed to start, which is the case where due routine members otherwise sit unread.
    """
    try:
        from llc.scheduler.schedule_reconcile import SCHEDULE_RECONCILE_INTERVAL_SECONDS, reconcile_loop

        app.state.schedule_reconciler_task = asyncio.create_task(reconcile_loop(), name="llc-schedule-reconciler")
        logger.info("LLC schedule reconciler: started, every %.0fs", SCHEDULE_RECONCILE_INTERVAL_SECONDS)
    except Exception:
        logger.exception(
            "LLC schedule reconciler NOT started; a member lost from the schedule stays lost until restart"
        )


async def start_telegram_poller(app: FastAPI) -> None:
    """Start the Telegram polling ingest (#19010); it idles unless polling mode is selected."""
    try:
        from services import telegram_polling

        await telegram_polling.start_polling(app)
    except Exception:
        logger.exception("Telegram poller NOT started; polling ingest mode will receive nothing")


__all__ = [
    "start_background_workers",
    "start_doc_sync_queue_worker",
    "start_realtime_call_sweeper",
    "start_schedule_reconciler",
    "start_telegram_poller",
    "start_vector_reconciler",
    "wire_llm_service",
    "wire_llm_spend_recorder",
]
