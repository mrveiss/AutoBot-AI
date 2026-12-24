# AutoBot Task Primitives

Small, single-purpose, reusable helpers. Every new extraction adds a row here.
See #5060 for the extraction-first methodology.

| Primitive | Module | Signature | Consumers | Issue |
|-----------|--------|-----------|-----------|-------|
| `bounded_gather` | `autobot-backend/orchestration/primitives/concurrency.py` | `bounded_gather(coros, max_parallel, *, return_exceptions=True)` | `Orchestrator._execute_agents_in_parallel`, `SubagentDispatcher.spawn_parallel_tasks` | #5059 |
| `lazy_singleton` | `autobot_shared/singleton_factory.py` | `lazy_singleton(factory) -> Callable` — double-checked locking; raises `RuntimeError` if called again with **different** args (#5445) | `utils/semantic_chunker.py`, `utils/semantic_chunker_gpu.py` | #5423 |
| `async_lazy_singleton` | `autobot_shared/singleton_factory.py` | `async_lazy_singleton(factory) -> Callable[[], Awaitable]` — async double-checked locking; factory may be sync or `async def` | `intelligence/os_detector.py`, `conversation_file_manager.py`, `code_embedding_generator.py`, `npu_integration.py` (×3), `utils/distributed_service_discovery.py` | #5632 |
| `retry_with_backoff` | `autobot-backend/orchestration/primitives/retry.py` | `retry_with_backoff(fn, *, max_retries=3, base_delay_s=1.0, max_delay_s=60.0, retryable_exceptions=(Exception,), label="operation") -> T` — exponential back-off retry; re-raises last exception after all attempts | `Orchestrator` (via import), available for all orchestration callers | #5060 |
| `publish_event` | `autobot-backend/events/bus.py` | `publish_event(channel, event_type, payload, *, persist=PersistStrategy.MEMORY)` — unified two-bus facade wrapper; every call reaches EventManager + LiveEventManager | `Orchestrator.set_phi2_enabled` | #5060 |
| `finish_through_cancel` | `autobot_shared/async_compat.py` | `finish_through_cancel(work, *, name) -> T` — awaits work to its end through any number of cancellations, then raises the cancellation; a failure after a cancel is logged. For work that must not be left half done. No time limit of its own: the work needs one. Cannot survive loop shutdown | `chat_history/file_io.py`, `services/chunked_upload.py`, `services/knowledge/doc_index_orphans.py`, `services/log_env_override_purge_action.py`, `api/codebase_analytics/index_fence.py`, `services/knowledge/code_graph_records.py`, `llm_shared/provider_token_refresh.py` | #23782 |
