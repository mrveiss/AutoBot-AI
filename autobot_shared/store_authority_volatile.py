# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Concepts whose system of record is Redis or process memory (#15663).

Declare a new one here, with a ``note`` saying why it may be lost; ``store_authority`` states the
rules and composes the table.
"""

from __future__ import annotations

from autobot_shared.store_authority_types import Concept, Store

VOLATILE_CONCEPTS: dict[str, Concept] = {
    "fact_projection_repair_lease": Concept(
        name="fact_projection_repair_lease",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/api/knowledge_projection_repair.py",),
        rebuilt_by="It expires by itself; the next rebuild takes a new one.",
        note="Only says that a rebuild of fact entries is running (key knowledge:projection-repair:lease). No user "
        "data.",
    ),
    "auth_sessions": Concept(
        name="auth_sessions",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/auth_middleware.py",),
        rebuilt_by="Losing them logs users out; a new session is created by authenticating again.",
        note="Deliberate exception. A bearer session is a TTL'd capability, not user-owned state "
        "-- every entry is written with setex and the durable identity behind it is "
        "identity_and_rbac's Postgres rows.",
    ),
    "device_pairing_challenge": Concept(
        name="device_pairing_challenge",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/api/mobile_devices.py",),
        rebuilt_by="Losing a challenge means the user rescans the QR code.",
        note="Deliberate exception. The challenge is single-use and TTL'd; the credential it "
        "issues is device_credentials, which is durable in Postgres.",
    ),
    "mcp_client_tokens": Concept(
        name="mcp_client_tokens",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/services/mcp_client_tokens.py",),
        rebuilt_by="Nothing rebuilds them: only a digest of the secret is stored. An administrator mints a new token.",
        note="Deliberate exception (#22818). Each record holds the digest, scopes, label and minter of a token that an "
        "MCP client presents on every call. Losing them refuses every client until it gets a new token.",
    ),
    "vnc_desktop_pin": Concept(
        name="vnc_desktop_pin",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/services/slm_vnc_registry.py",),
        rebuilt_by="Losing the pin re-picks the desktop node deterministically from the SLM registry "
        "(slm_vnc_registry._pick_desktop: hostname, then node id).",
        note="Deliberate exception. The pin is a preference for the last chosen desktop node, shared by "
        "every worker so a viewer and its controls agree; the nodes themselves are the SLM registry's.",
    ),
    "doc_index_run_state": Concept(
        name="doc_index_run_state",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/services/knowledge/doc_index_lease.py",),
        rebuilt_by="The next backend start counts and records its own run; which documents are indexed is in "
        "the indexer's hash cache, not here.",
        note="Ephemeral by design (#24613): attempts and outcome of one start's documentation index run, with a "
        "TTL. Losing it lets the run be tried again and shows no run state.",
    ),
    "llm_provider_switch": Concept(
        name="llm_provider_switch",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/services/llm_provider_switch.py",),
        rebuilt_by="Nothing to rebuild: an administrator switches again.",
        note="Deliberate exception (#23730). One operator override shared by every worker, kept until cleared; "
        "the configured providers it chooses between live in settings.",
    ),
    "agent_work_claims": Concept(
        name="agent_work_claims",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=(
            "autobot_shared/coordination/work_claims.py",
            "autobot_shared/coordination/claim_fencing.py",
        ),
        rebuilt_by="The holding agent re-acquires the scope on its next work step.",
        note="Deliberate exception, and the ephemerality is the feature (#15947). A claim says "
        "which agent is holding which scope right now; a claim that outlived its holder would turn "
        "one crashed agent into a permanently blocked project, which is worse than the collision "
        "claims exist to prevent. Every claim carries a TTL and is renewed by its holder, so the "
        "durable record of the work is the a2a Task, never the claim. A fenced claim also keeps its "
        "last owner and its in-flight writes, and these outlive the claim on purpose (#23236). The code "
        "index holds its run claims and its queued mark here too; its holder is the running analysis.",
    ),
    "workflow_inapp_notifications": Concept(
        name="workflow_inapp_notifications",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/services/notification_service.py",),
        rebuilt_by="Nothing to rebuild: a missed in-app notice is re-raised by the next workflow lifecycle event.",
        note="Deliberate exception (#21045). The in-app store holds only workflow-lifecycle notices, in a "
        "Redis list with a 7-day TTL and no durable copy, so it is not a projection of anything. It never "
        "receives router notices; those are durably recorded in the company activity log.",
    ),
    "code_intelligence_analyses": Concept(
        name="code_intelligence_analyses",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/api/code_intelligence_analysis_store.py",),
        rebuilt_by="Nothing to rebuild: an analysis is a point-in-time snapshot of the submitted snippet; "
        "re-running the analysis writes a new one rather than restoring the old.",
        note="Deliberate exception (#18748). The history, trends and compare routes read a bounded "
        "window of recent analyses (count cap and retention TTL, both env-backed); the snippet itself "
        "stays with the caller, so the snapshot is a convenience record, not the only copy of anything.",
    ),
    "terminal_session_state": Concept(
        name="terminal_session_state",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/services/agent_terminal/session_state.py",),
        rebuilt_by="SessionManager.get_session refreshes a worker's copy from the Redis record before use (#20674).",
        note="Deliberate exception (#20674). A terminal session and its pending approval are live, "
        "TTL'd hot-path state that only has meaning while the session runs; the durable record of a "
        "decision is the approvals mirror row. Each worker's in-memory copy is a cache: it is refreshed "
        "from Redis before a decision, a save is refused when the stored version moved on, and one "
        "decision per approval is claimed atomically.",
    ),
    "autoresearch_proposal": Concept(
        name="autoresearch_proposal",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/services/knowledge/autonomous_loop.py",),
        rebuilt_by="An expired proposal is re-proposed by the next loop cycle.",
        note="Deliberate exception. The pending-approval payload is a 7-day handoff between the "
        "loop and its operator; the configuration it proposes is durable only once accepted.",
    ),
    "request_idempotency": Concept(
        name="request_idempotency",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/middleware/idempotency_middleware.py", "autobot_shared/idempotency.py"),
        rebuilt_by="Nothing rebuilds it. Losing a key means a replayed request is executed a "
        "second time rather than returning the stored response.",
        note="Deliberate exception, and narrower than it looks. The record is a TTL'd receipt "
        "for one request, not user-owned state -- the durable effect it guards lives in "
        "whatever store the handler itself writes. Declared because Redis is the AUTHORITY "
        "here rather than a projection, which this registry requires justifying (#17450). "
        "It is single-store, so the dual-store guard was never going to surface it: it "
        "belongs by judgement, not because a detector found it.",
    ),
    "agent_live_state": Concept(
        name="agent_live_state",
        system_of_record=Store.PROCESS,
        projections=(Store.REDIS,),
        write_sites=("autobot_shared/coordination/ledger_projection.py",),
        rebuilt_by="initialization.agent_presence_sync._sync_once republishes the whole snapshot "
        "(ledger_projection.publish) every presence sweep; the Redis copy expires after "
        "AUTOBOT_LEDGER_PROJECTION_TTL_S, so a restart or a stopped backend leaves nothing "
        "stale behind. What a process exit loses is the live state itself: presence, "
        "unread peer messages and idle waits are rebuilt only as agents report again.",
        note="Agent presence (incl. AI-stack agents and live sessions), pending peer-message "
        "metadata and idle subscriptions (#18632). Process-local by design (#16947 section 6); "
        "the Redis projection exists only so the SLM admin ledger can read them, per the owner "
        "ruling on #18632. Peer-message content is never projected.",
    ),
    "service_container_state": Concept(
        name="service_container_state",
        system_of_record=Store.PROCESS,
        projections=(),
        write_sites=("autobot-backend/dependency_container.py",),
        rebuilt_by="Nothing rebuilds it. A start registers the services and builds them again; which services "
        "a shutdown had begun to close is gone with the process that was shutting down.",
        note="The service container's registrations, built instances, shutdown hooks and lifecycle state (#17450). "
        "Lifecycle state is not a cache: a lookup refuses a service the running shutdown has begun to close. "
        "Process-local because the instances are live objects of this process.",
    ),
    "knowledge_change_notes": Concept(
        name="knowledge_change_notes",
        system_of_record=Store.PROCESS,
        projections=(),
        write_sites=("autobot-backend/knowledge/change_events.py",),
        rebuilt_by="Nothing rebuilds it. A note not yet published is lost with the process; the facts and relations "
        "themselves are stored before they are noted, and a view reads them again when it reconnects.",
        note="Committed knowledge changes waiting for the next coalesced live event (#23560). "
        "Process-local because the process that wrote the change publishes it.",
    ),
    "shared_collection_reads": Concept(
        name="shared_collection_reads",
        system_of_record=Store.PROCESS,
        projections=(),
        write_sites=("autobot-backend/utils/chroma_shared_read.py",),
        rebuilt_by="The next request reads the store again. A restart ends the running reads together with the "
        "requests that wait for them.",
        note="Who waits for each running collection read, and the signal that stops it (#24586); and, for a "
        "bounded time, the findings of a completed run and the declaration ids in list order, one of each per "
        "source (#24627). Process-local: each worker reads again what it does not hold.",
    ),
    "slm_backup_job_holds": Concept(
        name="slm_backup_job_holds",
        system_of_record=Store.PROCESS,
        projections=(),
        write_sites=("autobot-slm-backend/services/backup_jobs.py",),
        rebuilt_by="Nothing rebuilds it. A restart empties the set together with the asyncio tasks it "
        "tracks; startup reconciliation then marks a pending backup that no job holds as failed.",
        note="Which backups and nodes a backup or restore job of this process is working on (#24267, #24367). "
        "Process-local because the jobs are tasks of this process; a second worker would not see the holds.",
    ),
    "chat_running_turns": Concept(
        name="chat_running_turns",
        system_of_record=Store.PROCESS,
        projections=(),
        write_sites=("autobot-backend/chat_workflow/turn_registry.py",),
        rebuilt_by="Nothing rebuilds it: a turn that runs when the process ends stops with it.",
        note="The chat turns running in this process and what decides why one is cancelled (#17273, #16805). "
        "They hold the turns' tasks, which are objects of this process; a second worker does not see them.",
    ),
    "pre_auth_lockout": Concept(
        name="pre_auth_lockout",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=(
            "autobot-backend/mcp_server/auth_throttle.py",
            "autobot-backend/mcp_server/auth_throttle_store.py",
        ),
        rebuilt_by="Nothing rebuilds it. Losing the Redis state drops back to per-process "
        "counting, where a restart clears every lockout and every failure count.",
        note="NOT a deliberate exception -- a declared inadequacy (#17450). The lockout lives "
        "in an OrderedDict on a module-level singleton, so it is per worker and per "
        "process lifetime. Two consequences: a restart clears it mid-attack, and with "
        "uvicorn --workers N the effective threshold is N x the configured one. The "
        "backend runs --workers 1 today (measured), so the second is latent, not live -- "
        "but nothing ties the throttle's correctness to that value, so raising worker "
        "count for throughput would silently weaken an authentication control. "
        "#8170 already states this exact principle for LLM rate limits and was scoped to "
        "them. Declared here so the weakness is visible to the registry that exists to "
        "surface it, rather than absent from it. Shared state landed with #17450: Redis when it "
        "answers, this per-process path when it does not. Degrading was the owner's "
        "decision -- the worst case equals what shipped before, so it adds no outage "
        "mode and no new attack, where fail-closed would let anyone who can degrade "
        "Redis cause a total auth outage. Every state change is logged, because an "
        "unlogged fallback becomes permanent.",
    ),
    "voice_realtime_session": Concept(
        name="voice_realtime_session",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/services/voice_realtime_telemetry.py",),
        rebuilt_by="Nothing rebuilds it: a finished record is read back only for the recent-sessions listing. "
        "The per-process map is a fallback for when Redis is off or down, never read ahead of Redis.",
        note="Per-session cost and duration accounting for a realtime voice session (#7421, #21678). "
        "Ephemeral by design: the key carries a TTL of voice_realtime_session_ttl_days and only feeds cap "
        "checks and the recent-sessions view. Redis is shared by every worker, so updates are made under "
        "WATCH/MULTI; a local copy read first would go stale and let session end overwrite another "
        "worker's usage.",
    ),
    "voice_realtime_call": Concept(
        name="voice_realtime_call",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/services/voice_realtime_calls.py",),
        rebuilt_by="Nothing rebuilds it: an entry lives from the call's negotiation until the server or the client "
        "ends the call. If it is lost the server can no longer end that call.",
        note="The realtime voice calls in progress and the time each has to end by. Operational state shared by "
        "every worker, kept whatever the telemetry consent; it holds ids and a deadline, nothing said in the call, "
        "and expires a day after the deadline.",
    ),
    "task_events": Concept(
        name="task_events",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/events/stream_manager.py", "autobot-backend/events/task_index.py"),
        rebuilt_by="The record is the Redis streams (global and per-task, trimmed to a bounded history) plus one "
        "payload hash per event. The per-task id sorted set (task_index_prefix) is a projection of the same "
        "store and exists only to find payloads whose stream entry was trimmed: delete_task_events unions it "
        "with the stream, and it is trimmed by age and by cap on every write (events/task_index.py). It is a "
        "deletion aid, not a second original: losing it leaves payloads to their TTL.",
        note="Event replay and audit data for agent tasks. Ephemeral by design: every payload hash and its "
        "index entry expires after AUTOBOT_EVENT_STREAM_DATA_TTL_SECONDS (7 days by default) and the streams are "
        "trimmed (#23255, #23256). Nothing durable reads these back; the in-memory manager is the test double.",
    ),
    "npu_worker_observations": Concept(
        name="npu_worker_observations",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=(
            "autobot-backend/services/npu_worker_manager.py",
            "autobot-backend/services/npu_worker_probe_record.py",
        ),
        rebuilt_by="The next health check writes a worker's status and metrics again; the latency window, "
        "the probe's run of failures and its turn lease fill again with the next probes.",
        note="Ephemeral by design: what was last seen of a worker, each key with a TTL (#24441, #24446). "
        "The registered workers are in the manager's YAML file, not here. Losing these shows a worker as "
        "unchecked and forgets a run of failed probes until it is seen again.",
    ),
    "npu_task_assignments": Concept(
        name="npu_task_assignments",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=(
            "autobot-backend/services/npu_worker_manager.py",
            "autobot-backend/services/npu_worker_failover.py",
        ),
        rebuilt_by="Nothing rebuilds it: the next task a worker is given is recorded again.",
        note="Which tasks of the Redis task queue each worker holds, and their move back to that queue when "
        "the worker is dead (#2496, #24446). It is as durable as the queue it points into, which has no "
        "other copy: a lost Redis loses the waiting and running tasks and this record with them.",
    ),
    "npu_script_task_queue": Concept(
        name="npu_script_task_queue",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-infrastructure/shared/scripts/utilities/npu_worker.py",),
        rebuilt_by="Nothing rebuilds it: a lost task is sent again by whoever queued it.",
        note="The pending, processing, completed and failed lists of the standalone NPU worker script "
        "(#24370). A work queue with no other copy; a task stays in the processing list until its outcome "
        "is published in the same step.",
    ),
    "approval_action_registry": Concept(
        name="approval_action_registry",
        system_of_record=Store.PROCESS,
        projections=(),
        write_sites=("autobot-backend/services/approval_execution.py",),
        rebuilt_by="The base and each loaded package register their actions again in the next process. The hold a "
        "package has on a name is not rebuilt for a package that is not loaded there.",
        note="Handlers, proposers, decision reviews, who may create or decide, and which package holds a name "
        "(#23844). The approvals themselves are Postgres rows. Lost with the process, per worker: an approval of an "
        "unloaded package's action is still not approvable, but the name is no longer held against another "
        "package and a declined one records no failure.",
    ),
    "llm_observer_registry": Concept(
        name="llm_observer_registry",
        system_of_record=Store.PROCESS,
        projections=(),
        write_sites=("autobot-backend/llm_shared/observability/registry.py",),
        rebuilt_by="The base and each loaded package register their observers again in the next process.",
        note="The registered LLM observers and which package registered each (#23844). The owner is keyed by the "
        "observer object's id, so it means nothing outside this process. Per worker; no user data.",
    ),
    "egress_origin_registrations": Concept(
        name="egress_origin_registrations",
        system_of_record=Store.PROCESS,
        projections=(),
        write_sites=("autobot_shared/egress_allowlist.py",),
        rebuilt_by="The base and each loaded package register their origin providers and sources again in the next "
        "process.",
        note="Which providers and sources feed the internal-origin allow-list and which package added each (#23844). "
        "They are callables, so they live and die with the process; the origins they answer are read from their own "
        "stores. Per worker.",
    ),
    "plugin_unload_state": Concept(
        name="plugin_unload_state",
        system_of_record=Store.PROCESS,
        projections=(),
        write_sites=("autobot_shared/plugin_attribution.py", "autobot_shared/plugin_sdk/lifecycle.py"),
        rebuilt_by="A package records its reversals again when it loads. A recorded cleanup failure is not rebuilt: "
        "after a restart the load report no longer names it and only the log line remains.",
        note="What to undo when a package is unloaded, and what it could not clean up (#23844, #18023). The "
        "reversals undo registrations held in this process only. Per worker.",
    ),
    "live_event_connections": Concept(
        name="live_event_connections",
        system_of_record=Store.PROCESS,
        projections=(),
        write_sites=("autobot-backend/live_event_manager.py",),
        rebuilt_by="Clients subscribe again when they reconnect; each part of the application registers its shutdown "
        "work again in the next process.",
        note="Who is connected and subscribed in this process, their send queues, and the work to end at "
        "shutdown (#24508). Sockets and callables live and die with the process. Per worker.",
    ),
    "live_event_relay_publish": Concept(
        name="live_event_relay_publish",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/events/live_relay.py",),
        rebuilt_by="Nothing to rebuild: a client that missed events is told to read its state again.",
        note="What the relay's scripts write (#24508): the channel sequence autobot:events:seq:*, the replay "
        "stream autobot:events:channel:*, its lost-write marker autobot:events:channel:*:broken-from and the "
        "per-publish token autobot:events:channel:published:*. Prefixes are the defaults of "
        "constants/event_stream_constants.py; every key has a lifetime.",
    ),
    "mcp_resource_followers": Concept(
        name="mcp_resource_followers",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/services/mcp_resource_channels.py",),
        rebuilt_by="A subscriber subscribes again; the file watch rule is registered again at start.",
        note="autobot:mcp:resource:* holds who follows a resource and autobot:mcp:resource:watch:* which "
        "process watches its file (#24551); both have a lifetime. The module also keeps the registered "
        "file watch rule, a callable held per worker.",
    ),
    "mcp_resource_subscriptions": Concept(
        name="mcp_resource_subscriptions",
        system_of_record=Store.PROCESS,
        projections=(),
        write_sites=("autobot-backend/services/mcp_subscription_manager.py",),
        rebuilt_by="Subscribers subscribe again; watchers and the set of recorded URIs fill again as they do.",
        note="This process's subscriptions, file watchers and which URIs it has recorded for the others "
        "(#24551). Per worker.",
    ),
    "workflow_run_owner": Concept(
        name="workflow_run_owner",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/services/workflow_automation/owner_record.py",),
        rebuilt_by="The process that holds the workflow writes the record again while it holds it.",
        note="autobot:workflow:owner:* is the owner's principal id, with a lifetime, so that another process "
        "can apply the rule of the workflow's channel (#24508). Without a record only administrators are "
        "let in.",
    ),
    "chat_latest_message": Concept(
        name="chat_latest_message",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/chat_workflow/turn_marks.py",),
        rebuilt_by="The user's next message in the chat writes it again.",
        note="Deliberate exception (#16805). Says which message of a user in a chat is the newest, so an "
        "earlier one still waiting to start gives way. Kept ten minutes; the messages are in the chat history.",
    ),
    "transcriber_run_progress": Concept(
        name="transcriber_run_progress",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/transcriber/run_progress.py",),
        rebuilt_by="Nothing rebuilds it: a run writes its own entry as it goes, and the progress stream shows the "
        "recording's status without it.",
        note="Stage and share done of one transcription run, keyed by recording and run id (#18746). Ephemeral "
        "by design: it means nothing once the run ends, and expires after "
        "AUTOBOT_TRANSCRIBER_PROGRESS_TTL_SECONDS.",
    ),
    "cross_language_runs": Concept(
        name="cross_language_runs",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/utils/cross_language_runs.py",),
        rebuilt_by="Running the cross-language analysis again writes the task record, the marks and the result.",
        note="Deliberate exception (#22612). Which source a task belongs to, whether its result was published and "
        "how the last run ended, each kept for 24 hours. The findings are derived from the source tree. The "
        "latest-task pointer is written through utils/celery_task_status.py, which other analyses share.",
    ),
    "codebase_last_results": Concept(
        name="codebase_last_results",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/utils/last_analysis_results.py",),
        rebuilt_by="Running the analysis again writes the result.",
        note="Deliberate exception (#20491). The last finished result of each analysis of a code source, derived "
        "from the source tree. It expires after AUTOBOT_LAST_ANALYSIS_RESULT_TTL_SECONDS and goes with its source.",
    ),
}
