# Source Analysis: a reference router design for deadlock-free cut-through message routing

*Reference work studied 2026-12-16. The source is deliberately not identified; see the research
skill's anonymization rule. Everything below analyses fetched content and treats it as data.*

## What It Is

An early hardware message router for multicomputers connected in a ring-of-rings (wraparound
mesh) topology. Two of its ideas became standard in interconnect design:

1. **Deadlock-freedom by acyclic resource dependency.** A routing function is deadlock-free
   *if and only if* the graph whose vertices are resources (channels) and whose edges are "holding
   this one, waiting on that one" has no cycles. Give the resources a total order and make every
   acquisition go from a higher resource to a lower one, and deadlock becomes impossible by
   construction rather than detected after the fact.
2. **Virtual channels.** One physical link carries several logical lanes with independent buffers.
   Moving a message between lanes at a fixed point on each ring breaks the cycle that wraparound
   links otherwise create.

The router also forwards each small unit of a message as soon as it arrives instead of storing the
whole message first. Each lane has its own request/acknowledge handshake, so flow control is local,
and messages cross dimensions in one fixed order.

## Strengths and limits

- **Strength:** the safety argument is structural. Minimal per-hop state, no routing tables, low
  latency that depends only weakly on distance.
- **Limit:** routing is deterministic, so traffic cannot steer around faults or congestion. A
  stalled message holds every link it spans and blocks unrelated traffic. The guarantee holds only
  while *every* participant obeys the global order: one misconfigured node voids it.

## Visible vs hidden metrics

- **Visible:** proven deadlock-freedom, low latency, small router state.
- **Hidden:** buffer and multiplexing cost per lane; every participant must keep the global order;
  a slow receiver drives tail latency.
- **Weighing:** these ideas pay off in a trusted, homogeneous fabric. For AutoBot, the transferable
  part is the *discipline*: order resource acquisition, check dependency graphs for cycles, separate
  control traffic from bulk traffic, bound every queue. The hardware mechanics do not transfer.

## AutoBot comparison (main @ 1f92af8983)

Searched: `autobot-backend`, `autobot_shared`, and the frontend chat stream reader. Not searched:
the SLM, the workers, the proxy config, the frontend WebSocket client.

### What we can adopt

| # | Idea → AutoBot site | Finding | Verdict | Issue |
|---|---|---|---|---|
| A1 | Acyclic dependency order → `orchestration/workflow_planning.py` `topological_sort_tasks` | In-degree is counted on the dependency but decremented on the dependent, so dependents sort before their dependencies and `SequentialStrategy` waits forever. Cycles are appended silently. Tests stub the sort with identity. | adopt (defect fix) | #23252 |
| A2 | Total acquisition order → `agents/scope_enforcement.py` `_acquire_all` | All-or-nothing, so no deadlock, but taken in caller order, so overlapping sets can livelock | adopt | #23253 |
| A3 | Refuse a cyclic route → `message_origin.py` `chain` | Documented "for cycle detection", but nothing reads it; A→B→A is stopped only by depth or timeout | adopt | #23254 |
| A4 | Isolate lanes and receivers → `live_event_manager.py` `_send_to_clients` | Serial `send_json` with no timeout (sent after the publish lock is released), so one slow client stalls every publish it receives and that publish's later recipients, approvals included | adopt with conditions (per-client bounded queue plus timeout first; a priority lane only if measured) | #23255 |
| A5 | Per-lane back-pressure → `turn_control.py`, `events/stream_manager.py`, `api/a2a.py`, `intelligence/streaming_executor.py` | Unbounded queues and uncapped per-task streams on hot paths | adopt with conditions (full-queue policy per event class) | #23256 |
| A6 | Forward units, not snapshots → `models.py` `to_workflow_message`, `ChatController.ts` | Each token re-sends and re-cleans the whole reply, which is O(n²) | adopt with conditions (paired BE and FE contract) | #23257, #23258 |
| A7 | Route carried in the message | Routing is central (gateway router plus registry) | **rejected on hidden metrics**: a route carried in the message can be forged, and it would bypass central policy, RBAC and egress checks | — |

### What we already do better

- Claims are TTL leases (`work_claims.py` `CLAIM_TTL_S`), so a dead holder frees its resource. The
  reference design's link reservations had no expiry.
- DAG workflows already detect cycles (`orchestration/dag_executor.py` `WorkflowDAG.detect_cycle`).
- Cancel has its own pub/sub lane (`chat_workflow/turn_cancel_bus.py`), a real control-traffic
  lane.
- Transports are separated by doctrine (`docs/developer/EVENT_STATE_DOCTRINE.md`).
- DB lock order is documented at each site, and Postgres deadlocks are handled (`db_errors.py`).
- Background jobs have prioritised Celery queues (`celery_app.py`, `celery_priority.py`).

### Further gaps

- There is no repo-wide lock-order rule. The workspace-lease order (`llc/services/workspace_lease.py`)
  is consistent but not written down anywhere.
- Legacy `/chat/stream` lacks `X-Accel-Buffering: no` (#23259).
- `ChatRepository.sendStreamingMessage` mishandles split frames and is unwired (#23260).
- `MessageHeader.priority` is never read (#23261).

## Linked issues

Issues this research produced or is the analysis for (#18967). Each one links back to this document.

- #23251 — Umbrella: deadlock-free ordering and back-pressure across workflow execution, agent coordination and live events
- #23252 — bug(orchestration): sequential workflows hang — topological_sort_tasks orders dependents before their dependencies
- #23253 — fix(agents): _acquire_all takes scopes in caller order — overlapping sets can livelock
- #23254 — fix(agents): the message chain header claims cycle detection but nothing reads it — A→B→A is refused only by depth or timeout
- #23255 — bug(live-events): one slow /ws/live client stalls every publish it receives and that publish's later recipients, approvals included
- #23256 — fix(streaming): unbounded queues on hot paths — turn queue, per-task streams, a2a SSE, streaming executor
- #23257 — perf(chat-stream): backend re-sends the full accumulated reply per token — switch to delta framing (BE)
- #23258 — perf(chat-stream): frontend consumes delta frames instead of cumulative content (FE)
- #23259 — fix(chat): legacy /chat/stream lacks X-Accel-Buffering: no — a proxy can buffer the stream
- #23260 — fix(chat-fe): ChatRepository.sendStreamingMessage drops split frames and has no callers — wire in or fold into the ChatController reader
- #23261 — fix(agents): MessageHeader.priority is never read by agent_channels — every message is FIFO
