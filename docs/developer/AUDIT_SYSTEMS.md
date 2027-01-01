# Audit and event-record systems (#17225)

Re-verified against `main` when D1/D2/D3/D5/D6 landed. Counts are call sites in non-test Python, found
by grepping the **behaviour** (a store write onto an audit-shaped key, an audit ORM row, an
`INSERT INTO ...audit`, an append to an audit path), not only the symbol names. The guard
`repo_tests/audit_writer_single_source_17225_test.py` applies the same detector to the tree and
fails on a writer outside the pinned set.

The first inventory (eight stores plus one non-store writer) was incomplete: a behaviour sweep found
five more audit stores it had missed. They are rows 9-13 below. Row 9 became the system of record
(D1, owner decision 2026-10-11). Rows 5 and 10-13 are decided and tracked separately: #18284 (rows 5
and 10), #18285 (row 11), #18286 (row 12); row 13 stays the SLM's own node-operation log.

## The canonical service

`autobot-backend/services/audit/`:

| Module | Role |
|---|---|
| `audit.py` | The one write path (`record`, `emit`, `emit_security`/`emit_compliance`/`emit_knowledge`, `audit_record`) and read path (`query`, `query_filtered`, `query_events`, `count_since`), plus `apply_retention` and `rebuild_projection`. Every producer reaches `record`, which also feeds threat detection (#13562), writes the `audit_logs` row, then the projection. |
| `store.py` | The system of record: Postgres `audit_logs`. Inserts rows, answers every query (one SQL statement per question), counts. Declares `system_of_record("audit_trail")`. |
| `taxonomy.py` | `AuditEvent`, `AuditCategory`, `AuditFilter`, and the action vocabularies: `AuditAction` (the canonical dotted one, see "Action vocabulary" below), `ComplianceEventType` and `AuditEventType`. |
| `projection.py` | The Redis projection, and the only module that writes an `audit:` key: `audit:unified` plus `audit:category:<cat>`. Rebuilt from `audit_logs` by `rebuild_projection`; nothing reads it as an answer. |
| `retention.py` | The one retention policy table (D5). |
| `purge.py` | The one purge path, used by the nightly task and the admin cleanup endpoint. |
| `knowledge_view.py` | `KnowledgeAuditLog`: the knowledge audit API's views over KNOWLEDGE events. |

`autobot_shared/user_management/audit_rows.py` `audit_row` is the one constructor of an `audit_logs`
row -- used by `store.py` and by the shared RBAC, organisation and team writers, so both processes
(backend, SLM) write one schema.

"Everything recorded for user U in window W" is one call: `query(actor_id=U, from_ts=..., to_ts=...)`,
one `SELECT ... WHERE actor = U AND created_at BETWEEN ...` across every category and every writer.
`query_filtered` raises `AuditStoreUnavailable` when the store cannot be read, so an unreadable
trail is never reported as an empty one (#13258).

## Tamper evidence (#17219)

`audit_logs` is **tamper-evident, not immutable**. Every row written after the genesis anchor carries
`chain_seq` (gap-free), `prev_hash`, `row_hash = SHA-256(prev_hash || canonical(row))`, `row_mac =
HMAC-SHA-256(key, row_hash)` and `key_id`. One serialization and one hash function live in
`autobot_shared/audit_chain.py`; the writer (`autobot_shared/audit_chain_writer.py`, a `before_insert`
listener on `AuditLog`) and the verifier (`services/audit/integrity.py`) both use it.

| Property | How |
|---|---|
| Every ORM insert is chained | the listener runs for the canonical service and for the identity writers that insert inside the caller's transaction; `repo_tests/audit_writer_single_source_17225_test.py` fails on a core or raw insert that would skip it |
| One chain per database | the backend database and the SLM's own database each have one; `pg_advisory_xact_lock` serializes writers (bounded wait, `AUTOBOT_AUDIT_CHAIN_LOCK_TIMEOUT_MS`), a partial unique index on `chain_seq` is the backstop |
| Gap-free | `chain_seq` is tail + 1 taken under the lock, not a database sequence: a rolled-back insert returns its number |
| Key | derived by HKDF from the secrets root key under its own label (`secrets_envelope.derive_audit_chain_key`), never stored; no key means no row is written and the SLM refuses to start (the backend already refuses without the root key) |
| Covered columns | `id`, `chain_seq`, `created_at`, `category`, `actor`, `action`, `resource_type`, `resource_ref`, `resource_id`, `outcome`, `details`, `ip_address`, `user_agent`, `session_id`, `org_ref`. Not `user_id`/`org_id`: deleting a user or organisation sets them to NULL and must not fail verification |
| Start | the genesis anchor (`audit_chain_anchors`) is written by the first chained insert and records how many rows predate the chain; those rows are pre-chain (`chain_seq IS NULL`), never rewritten and never reported as faults |

Verification: `POST /api/audit/integrity/verify` (admin, human only) and `python -m services.audit.integrity_command`
(exit 1 on a finding) run `integrity.verify_chain`, in one REPEATABLE READ snapshot. `GET /api/audit/integrity`
(admin) is a **status read, not a check**: it returns the current head and the last recorded result of any
process, which can be older than the table, so it never replaces a run. A run reports, with the sequence where found: a
modified row, a removed row (gap), a reordered row, a row whose MAC does not verify, and a row inserted
without a chain entry (the count of unchained rows differs from the genesis), and a stored `chain_seq` below 1. A failed verification is a
report; it never locks an operation out.

### Schedule and published head (#22005)

Deleting the last rows leaves a chain that still verifies, so the head is also published outside the table.
`services/audit/chain_watch.py` runs all of this; the state is in Redis under `audit_chain:`
(`services/audit/chain_head.py`).

| Beat entry | Default | What it does |
|---|---|---|
| `audit-chain-verify` | every hour | verifies the rows after the last clean run's checkpoint |
| `audit-chain-verify-full-daily` | 02:50 UTC | verifies the whole chain; the only scheduled run that sees an edit behind the checkpoint |
| `audit-chain-publish-head` | every minute | moves the published head forward and records the live one |

* **A lost head is made again by a verification, or by a publication that reports a fault.** Otherwise the frequent
  publication moves the head forward while the row it names is still in place. When that row is gone or is another
  one, it moves the head past the break, keeps the break on record and reports it as a failure. It verifies no rows
  itself; the next scheduled run is full.
* `tail_check` in the report says how the comparison went: `matched`, `broken` (finding `truncated_tail` or
  `replaced_head`), `rebuilt`, `missing`, `invalid`, `not_started`, or `unavailable` (Redis could not be read, so
  the tail was **not** checked). Trouble with Redis is never reported as tampering, but a break the audit log already
  names is reported then too, so the report is a failed one.
* A break stays in the sealed head, and so in every later report, while the head goes on covering new rows. The head
  keeps up to 20 breaks: the first one and the newest. The `audit.integrity_failed` event names them too, and a head
  that was lost gets them back from the 50 newest events, so emptying Redis does not turn a cut chain into a clean one.
  Every verification reads them that way, the command `python -m services.audit.integrity_command` included.
  An event the audit log refuses is written again by every publication until it is taken; the head says that one is due.
* **The way out of a known fault is an acceptance** through an approval, see "Accepting known findings" below. Nothing
  else takes a break off the record.
* The checkpoint is compared like the head, so losing one of the two does not hide a cut tail. What each of them
  shows is a finding of its own; a fault that both see is reported once.
* A lost head is made again from the table by the next verification, which is then a full one. It is reported as
  `rebuilt`, does not count as a success, and `mark_rebuilt_at` keeps the time in every later report: unless the
  checkpoint survived, rows removed from the end before then were never compared. The first run after an upgrade
  reports this too, because nothing was published before.
* The head and the checkpoint are sealed with the chain key. A head that does not verify is a finding
  (`published_head_invalid`), and is then made again.
* A failed verification stores its result, counts each finding kind, writes one `audit.integrity_failed` event and
  drops the checkpoint, so the next run is full. If Redis does not take the failure, the event has the same effect. A
  run that only repeats breaks on record still fails, is counted and writes its event (`nothing_new`), but keeps its
  checkpoint, so later runs read only new rows again. A changed row keeps every run full. A clean run that was
  overtaken by a failure is not stored, and one that a newer run overtook leaves that run's result and checkpoint
  alone. A report lists every finding about the tail and at most
  `AUTOBOT_AUDIT_VERIFY_MAX_FINDINGS` findings in rows, and counts all.
* Metrics: `autobot_audit_chain_head_seq`, `autobot_audit_chain_last_success_timestamp_seconds{scope}` and
  `autobot_audit_chain_verification_failures_total{kind}`. The runs happen in a Celery worker, which nothing scrapes,
  so the backend's metrics route reads the values from Redis; when it cannot, the series are left out, not 0.
* Alerts (`autobot-monitoring/alerts-audit-chain.yml`): a failure, a head that went down, no clean run for too long,
  no full run at all, and no known state.

### Database guard (#22004)

The chain shows a change afterwards; the guard makes the statement fail. Both databases get the same triggers from
`autobot_shared/audit_chain_guard.py`, through Alembic revision `20261227_141` and the SLM migration
`add_audit_logs_guard`. Apart from one rule of order (below), they refuse nothing until `audit_chain_anchors` holds a
row of kind `guard`. `services/audit/db_guard.py` writes that row after the first clean verification of the whole
chain whose tail matched: the daily run, a run over new rows that had to become a full one, or `POST
/api/audit/integrity/verify`. The run that makes the published head does not count, so where nothing was published
before it takes a second full run. Right after that the whole chain is verified once more: only from then on do the
rows stay as they are, so that run judges what the guard keeps.

| Table | Refused once the guard is on | Still allowed |
|---|---|---|
| `audit_logs` | DELETE, TRUNCATE (also through a CASCADE), an INSERT without `chain_seq` or without well-formed digests in `row_hash` and `row_mac`, every other UPDATE that changes something | an INSERT with a chain entry; `user_id` or `org_id` becoming NULL with every other column unchanged, which is what deleting a user or an organisation does |
| `audit_chain_anchors` | UPDATE, DELETE, TRUNCATE, a second genesis | an anchor of another kind |

One thing is refused also before that: a `guard` row while there is no genesis.

* **What it stops:** a mistaken, buggy or injected statement, also one that runs as the application's own role.
* **What it does not stop:** the role that owns the tables can drop or disable a trigger or drop the table, and a
  superuser can do anything. The runtime role is most likely the owner today; splitting the two is the open part of
  #22004. The chain and its published head still show such a change.
* **A damaged chain is not guarded.** While a full verification finds an open fault, the guard does not switch on;
  each such run logs a warning saying so. Once the known faults are accepted (below), the next full verification
  without another one switches it on.
* **Inserts stay possible**, and a row that is in cannot be removed. Whoever can run SQL can still add a false row with
  made-up hashes. The verification reports it, but the writer numbers on from it, and with the highest possible
  `chain_seq` no further audit row can be written until the table's owner removes that row.
* **Is it on?** `SELECT seq, created_at FROM audit_chain_anchors WHERE kind = 'guard'`: `seq` is the last row that was
  verified before.
* **Lifting it.** No code path, no agent and no automatic step does, and none may: it is a decision for a person. The
  database does not enforce that. Whoever uses the role that owns the tables, or a superuser, can run
  `ALTER TABLE audit_logs DISABLE TRIGGER <name>`, and `ENABLE` afterwards. Rolling the migration back leaves the guard
  on, on purpose.
* **Is lifting recorded?** Not by PostgreSQL. Every full verification by the daily task or the admin route, clean or not,
  looks for the triggers; the command line only reads the chain. When one is missing or disabled, it
  records an `audit.guard_missing` event with the name, each time until it is back. Two things leave no event: lifting
  the guard and putting it back between two full runs, and replacing a trigger's function. A change to a chained row
  made meanwhile is still found by the chain.
* An `UPDATE` of stored audit rows in a migration fails, as it should (#17038). `ALTER TABLE` is **not** guarded: a
  changed column type or a dropped column rewrites or loses stored values without firing a trigger. Review those by hand.
* **Restoring a backup** works as described in [disaster-recovery.md](../operations/disaster-recovery.md): a whole dump
  removes the database, or the triggers, first and creates them again after the rows. The guard is then as it was in
  the backup. A backup older than the published head is reported as a cut tail, which can be accepted (below). Loading
  **only the data** into
  a guarded database is refused at the first row from before the chain; restore the whole backup instead.

### Accepting known findings (#23983)

A changed row stays changed, and a break at the tail stays on record, so every later verification reports it again. An
administrator can propose to accept what is known. `POST /api/audit/integrity/acceptance-requests` with a `reason`
(a signed-in human admin, never the service key) verifies the whole chain and files the open findings in the approval
queue. A second admin approves it; the proposer may only when there is no other admin. Nothing approves it by itself.
On approval the chain is verified again. Every proposed finding must still be there in the same state, or nothing is
accepted and the approval's comments say so. A finding that appeared meanwhile is not accepted and stays open. An
approval with no comment about the outcome was interrupted: look at `accepted_findings` in the next report, and propose
again if the findings are not there.

**Accept** a finding when you know what caused it and that nothing else is behind it, for example a cut tail after you
restored the database from a backup yourself.

**Do not accept** a change that nobody can explain. Investigate first: an acceptance switches the alarm for it off.

What an acceptance does:

* It adds one `audit_chain_anchors` row of kind `acceptance`: the findings, the reason, both people and the head at
  that moment, sealed with the chain key. Its `seq` counts the acceptances.
* Before that, the audit event `audit.findings_accepted` is written with the result `attempted`, the reason and the
  findings. When the audit log does not take it, nothing is accepted. A second row with the same `attempt_id` says how
  it ended (`success` or `error`); when that one cannot be written, the approval's comments say so. Only `success`
  means that the findings were accepted.
* Later reports list the finding under `accepted_findings`, with who, when and why. `ok`, `finding_counts`, the failure
  alert and the database guard look at open findings only.
* A finding matches only in the same state: for a row, its covered columns and stored chain fields; for a gap, the
  missing numbers; for unchained rows, the covered columns of every one of them; for a break at the tail, what is on
  record; for the genesis, its stored values. Another change, or a new fault elsewhere, fails again. While the number of
  unchained rows differs from the genesis, each verification therefore reads all of them, also those from before the
  chain. There is one exception: the check for unchained rows starts from their number. When that number is the one in
  the genesis again, for example because a row was added in the place of a deleted one, there is no such finding, with
  or without an acceptance.

What an acceptance does not do:

* It changes, repairs or removes no `audit_logs` row, and takes no break off the record.
* It cannot accept a missing genesis (`genesis_missing`), since nothing then says how many rows predate the chain,
  nor a published head that does not verify (`published_head_invalid`), which the same run makes again anyway.
* It is not open-ended: at most `AUTOBOT_AUDIT_ACCEPT_MAX_FINDINGS` (200) findings at once. With more, none can be
  proposed, because nobody would see them all. Raise the limit only after looking into why there are so many.
* It is not permanent against the role that owns the tables: before the guard is on, deleting the row makes its
  findings open again. A row whose seal does not verify accepts nothing and is a finding (`acceptance_invalid`).

Limits:

* Rows removed from the end before their head was published are not detectable. That is normally up to one publication
  interval. After the first start, or after Redis lost the head, no head is there to compare with until the next
  verification makes one, or a publication that reports a fault; the window then lasts until that run.
* A break whose event the audit log refused is known only to the published head until a later publication has written
  it. If Redis is emptied before that, the break is lost.
* Whoever can write Redis can delete the head and the checkpoint together, or put back older sealed copies; the
  first is reported as `rebuilt`, the second only weakens the comparison to that older head.
* The stored last result and the counters are not sealed. A verification on demand does not depend on them.
* A full run stops at the worker's time limit (`AUTOBOT_WORKER_LOOP_RUN_TIMEOUT`, one hour); it then shows up as a
  stale `scope="full"` success, or after 50 hours as a missing one, not as a failure.
* If Redis does not take a failure while an earlier clean run is still finishing, that run can store a checkpoint past
  the failure's event. Only the next daily full run then finds the fault again.
* If Redis does not take a failure, the checkpoint stays, and the next run or publication can report the same cut once
  more as a new break. A repeated report is preferred to a hidden second cut.
* Every run counts the rows without a chain entry, which no index covers: one scan of the table per run.
* The backend and SLM databases do not publish their heads to each other, and the SLM chain has no scheduled
  verification (#23981).
* The guard above does not stop the role that owns the tables, nor a superuser. The SLM database has the triggers,
  but nothing puts them into effect there yet (#23981).
* An attacker with the database, the root key and a published head defeats the chain.
* `key_id` is **not** covered by the hash: it names the key a row was MACed with, and the MAC itself binds the
  row to that key. Key rotation (a second `key_id`, a rotation anchor) is #23982; today there is one key.
* The chain lock is held from the insert's flush to the caller's commit, with a bounded wait
  (`AUTOBOT_AUDIT_CHAIN_LOCK_TIMEOUT_MS`, 5 s). Keep a transaction that writes an audit row short: a slow one
  stalls every other audit insert in that database, and a waiter past the bound fails its audit write.
* The "last result" of `GET /api/audit/integrity` is shared through Redis; without Redis each process answers with
  its own last run, which can be older than a failure another process found: `checked_at` says when it ran. A clean
  run over only part of the chain (`from_seq`) is returned but is never the last result, and a `from_seq` past the
  end is refused with 422.
  `POST /api/audit/integrity/verify` runs one verification at a time per process and answers 409 to a second.
* A genesis anchor missing while chained rows exist, and a stored hash or MAC that is not 64 lowercase hex
  characters, are reported as findings (`genesis_missing`, `modified_row`), never raised.
* `actor` is hashed, so an actor id cannot be erased from a chained row without a re-anchor.
* Chaining runs on PostgreSQL only; the in-memory SQLite of the unit tests writes complete, unchained rows.
* The stores in rows 5, 10, 11 and 12 above are not chained until they are recorded through the canonical
  service (#18284, #18285, #18286).

## Inventory

| # | Module | Store | Status | Writers | Retention | Tamper protection |
|---|---|---|---|---|---|---|
| 1 | `services/audit/` (canonical) | Postgres `audit_logs` (row 9), projected to Redis `audit:unified` + `audit:category:<cat>` | **Canonical.** `store_authority.py`: `audit_trail`, POSTGRES, projection REDIS. | All of rows 2, 3, 4, 7, 8 below, plus direct `emit`/`record` producers | Projection: `retention.py` table. Rows: not purged (see D5). | Hash chain with a keyed MAC from the genesis anchor (see "Tamper evidence", #17219). Triggers refuse a change once a full verification came out clean (see "Database guard", #22004). |
| 2 | `services/audit/audit_log.py` | Redis `audit_log:<user>` / `audit_log:global` | **Retired (D2), module deleted.** `AuditAction` moved to `taxonomy.py`; `audit_record` is the canonical helper. | 0. Callers already used the canonical bridge: 14 `audit_record` sites in `api/chat_sessions.py` (3), `api/knowledge.py` (5), `api/secrets.py` (2), `services/device_jwt.py` (1), `services/run_jwt.py` (3) | Old keys expire by their 90-day TTL | n/a |
| 3 | `services/audit_logger.py` | Redis `audit` database (db 10): daily `audit:log:<date>` and five index zsets, JSONL fallback | **Adapter (D3).** Stores nothing; `AuditEntry` is recorded as a SECURITY `AuditEvent` and read back from #1. | `audit_log()`: 18 sites in 11 modules (`api/feature_flags.py` 2, `api/knowledge_source_liveness.py` 1, `api/mcp_external_servers.py` 1, `api/memory_privacy.py` 6, `api/scheduler_toggles.py` 2, `services/approval_execution.py` 1, `services/mcp_external_bridge.py` 1, `services/orphan_repair.py` 1, `services/orphan_storage_cleanup_action.py` 1, `services/realtime_mcp_bridge.py` 1, `scripts/migrate_shared_facts_index.py` 1); `get_audit_logger().log`: 4 (`middleware/audit_middleware.py` 3, `services/gateway/egress_governor.py` 1). Reader: `api/audit.py` (6 endpoints). | db-10 keys expire by the TTL they were written with | n/a |
| 4 | `security_layer.py` `SecurityLayer.audit_log` | The canonical audit service (the former `audit_log_file` setting was retired, #18280) | **Routed through #1 (D6).** One tamper mechanism (the chain on `audit_logs`); no second hash chain. A record that cannot be scheduled is counted (`autobot_audit_write_failures_total`, `NotScheduled`). | 64 call sites in 15 modules (`api/agent.py`, `auth_middleware.py`, `auth_rbac.py`, `worker_node.py`, ...). Readers `get_command_history` and `get_audit_entries` (`api/security.py`). | Table (SECURITY) | via #1 |
| 5 | `models/workflow_audit.py` + `services/workflow_permission_service.py` | Postgres `workflow_audit_log` | Decided: record through #1 -- #18284. | 1 | None | Convention only |
| 6 | `middleware/audit_middleware.py` | Not a store: feeds #3 | via #3 | 3 | via #1 | via #1 |
| 7 | `services/event_log.py` | Redis `autobot:event_log` | **Retired (D2), module deleted.** `ComplianceEventType` moved to `taxonomy.py`. | 0. `api/voice_bundle_admin.py` (1, the only direct writer, whose records were invisible to the admin events API) and `api/auth.py` (2) now call `emit_compliance`. | Old key expires by its 90-day TTL | n/a |
| 8 | `knowledge/audit_log.py` | Redis `audit:user:<id>`, `audit:fact:<id>`, `audit:org:<id>` + `setex` bodies | **Retired (D2), module deleted.** `knowledge_view.KnowledgeAuditLog` records and reads KNOWLEDGE events in #1; the double write is gone. | 0 (no production caller ever called `log_event`). Reader: `api/knowledge_audit.py` (5 endpoints). | Old keys expire by their TTL | n/a |
| 9 | `autobot_shared/user_management/models/audit.py` (`AuditLog`) | Postgres `audit_logs` (+ `category`, `actor`, `session_id`, `resource_ref` from #17225; `chain_seq`, `prev_hash`, `row_hash`, `row_mac`, `key_id`, `org_ref` from #17219) | **The system of record (D1).** | All through `audit_row`: `services/audit/store.py`, `rbac_middleware.py` (denial audit, #14750), `organization_service.py`, `team_service.py`, `user_service_base.py` (the one UserService both backends use since #18267), the SLM's `services/rollback_audit.py` (a rollback request, #20214; the stale-file cleanup rows, #22033). | None | Hash-chained from the genesis anchor (#17219); rows before it are unchained |
| 10 | `services/secrets_audit_store.py` | SQLite `secrets_audit` | Missed. Decided: record through #1 -- #18284. | 1 module | None | None |
| 11 | `a2a/trust_score.py` | SQLite `trust_audit` | Missed. Decided: a domain history table emitting GOVERNANCE events -- #18285. | 1 module | None | None |
| 12 | `security/enterprise/compliance_manager.py` | Encrypted/plain JSONL under `audit_base_path` | Missed. Decided: wire in through #1 -- #18286. `ComplianceManager` has no production constructor call (exported only). | 1 module | None | Fernet encryption for sensitive events |
| 13 | SLM backend (`autobot-slm-backend/api/security.py`, its `user_service.py`) | SLM's own `AuditLog` table | Missed. A separate service. | 2 modules | n/a | n/a |

Not stores, recorded for completeness: `workers/audit_tasks.py` keeps code-audit **daemon state**
under `audit:testgaps:*`, `audit:dead_code:*`, `audit:claims:*`, `audit:deferred_findings`,
`audit:filing_status` (D4, below). `services/terminal_websocket/audit.py` and `api/secrets.py`'s
`audit_log()` write only to the application log. `autobot-infrastructure/shared/scripts/secrets_manager.py`
keeps an `audit_log.json` outside the guard's roots.

## Decisions (owner, 2026-10-10) and status

| # | Decision | Status |
|---|---|---|
| D1 | Postgres is the system of record; Redis a projection | **Done.** Owner decision 2026-10-11: extend the existing `audit_logs` table instead of adding `audit_event`. Alembic `20261011_098` (backend) and `add_audit_logs_canonical_columns` (SLM `slm_users` database) add `category` (NOT NULL, server default `security`), `actor`, `session_id`, `resource_ref` and two indexes -- additive, no existing row rewritten. `record` writes the row, then the projection; every read is a query on the table. The guard fails on any `AuditLog(...)` outside `audit_row` (the SLM's own `slm_node_audit_logs` model excepted). |
| D2 | Retire #2, #7, #8 by repointing callers; old keys expire by TTL | **Done.** Modules deleted, callers repointed, guard forbids their import. No stored data was touched. |
| D3 | `audit_log()` becomes an adapter onto #1 | **Done.** |
| D4 | Daemon keys get their own prefix | **Not implemented: needs a data move.** `audit:deferred_findings` is a dead-letter queue with no TTL; renaming the key in code orphans every queued finding, and `audit:dead_code:last_inventory` is the diff baseline (losing it re-files every finding). The move needs a `RENAME` of the existing keys at the same moment as the code change, which is a #17038 action. The harm the shared prefix caused (the retention task trimming daemon zsets) is gone with D5: the purge no longer scans `audit:*`. |
| D5 | One retention policy table | **Done for the projection.** `retention.py` (`AUTOBOT_AUDIT_<CATEGORY>_RETENTION_DAYS`, defaults 90/90/365/365) drives the projection TTLs and the one purge path. `audit_logs` rows are not purged: deleting compliance records is an owner decision (#17038), and a purge would have to write a `reanchor` row (see "Tamper evidence"). `AUTOBOT_AUDIT_RETENTION_DAYS` stays the nightly purge's on-switch (0 = off) and only ever shortens a period. The old task trimmed every `audit:*` zset at one period, cutting 365-day records at 90. |
| D6 | Route `security_layer.py` through #1 | **Done.** |

## Behaviour changes a reviewer should know

* `audit.emit(AuditEvent(...))` records the event it is given. It used to be shadowed by an
  `ComplianceEventType` bridge, so 7 producers (`services/task_claim.py`, `api/voice_bundle_user.py` x2,
  the four retention tasks) recorded a COMPLIANCE event whose action was the event's repr.
* A producer on a thread with no running loop (a sync FastAPI handler, a worker thread) hands its
  record to the serving loop instead of dropping it.
* Reads scan newest-first (`zrevrangebyscore`), so a trail longer than the scan cap shows its most
  recent records, not its oldest.
* The operation-audit dashboard (`api/audit.py`) and the security-layer views now show records from
  every producer -- including the RBAC denials and org/team changes already in `audit_logs` -- for
  the same filters. Records written to the retired Redis stores before the upgrade are not shown
  (they stay in Redis until their TTL).
* Every audit record now costs one Postgres insert. If the insert fails, the projection is still
  written and the loss of the durable copy is logged and counted
  (`autobot_audit_write_failures_total`).
* `GET /api/security/audit-log` returns newest-first.

## Action vocabulary (#18716)

One concept used to be stored under several spellings (login: eight), and every reader matched exactly
one of them. The owner decision of 2026-10-20: the canonical form is the dotted `<resource>.<verb>`.

**Home.** The vocabulary is `AuditAction` in `autobot-backend/services/audit/taxonomy.py`. The one
mapping from every older spelling to it is `ACTION_ALIASES` in `autobot_shared/audit_actions.py`
(`canonical_action()` on write, `spellings_of()` on read). The mapping lives in the shared package
because `autobot_shared` must not import backend code; the guard fails when an alias target is not an
`AuditAction` member. This table is a copy of `ACTION_ALIASES`; the code is the source.

**The three spellings** an event was stored under, one example each (`api_key` creation):

| Vocabulary | Defined in | Spelling | Status |
|---|---|---|---|
| `AuditAction` | `autobot-backend/services/audit/taxonomy.py` | `api_key.create` | **Canonical**, what `audit_logs.action` now holds |
| `IdentityAuditAction` | `autobot_shared/user_management/models/audit.py` | `api_key_created` | Public constant set; `audit_row` canonicalises it on write |
| `ComplianceEventType` | `autobot-backend/services/audit/taxonomy.py` | `api_key.created` | The public event-log contract; `taxonomy.action_name()` maps it on write |

Rows stored before #18716 keep their old spelling (in `audit_logs` and in the Redis projection
`audit:unified` / `audit:category:<cat>`) until the approved rewrite (#17038); readers match them through
`spellings_of()`.

| Older spelling(s) | Canonical |
|---|---|
| `login`, `login_success`, `login_successful`, `login_attempt`, `login_attempt_locked_account`, `login_failed`, `sso_login`, `user.login` | `auth.login` |
| `logout`, `user.logout` | `auth.logout` |
| `config.changed`, `config.change`, `settings_updated` | `config.update` |
| `file_delete`, `conversation_file_delete`, `document.deleted` | `file.delete` |
| `file_upload`, `document.uploaded` | `file.upload` |
| `file_download` | `file.download` |
| `file_create` | `file.create` |
| `user_created`, `user.created` | `user.create` |
| `user_deleted` | `user.delete` |
| `user_updated` | `user.update` |
| `role_assigned` | `role.assign` |
| `role_revoked` | `role.revoke` |
| `user.role_changed` | `role.change` |
| `password_changed` | `password.change` |
| `api_key_created`, `api_key.created` | `api_key.create` |
| `api_key_revoked`, `api_key.deleted` | `api_key.revoke` |
| `mfa_verified`, `mfa_failed`, `backup_code_used` (#19035; `outcome` says which) | `auth.mfa` |
| `mfa_enabled` / `mfa_disabled` | `mfa.enable` / `mfa.disable` |
| `account_locked` / `account_unlocked` | `auth.lockout` / `auth.unlock` |
| `permission_denied` | `access.denied` |
| `password_reset_requested` / `password_reset_completed` | `password.reset_request` / `password.reset` |
| `sso_linked` / `sso_unlinked` | `sso.link` / `sso.unlink` |
| `user_activated` / `user_deactivated` | `user.activate` / `user.deactivate` |
| `team_created`, `team_updated`, `team_deleted` | `team.create`, `team.update`, `team.delete` |
| `team_member_added`, `team_member_removed`, `team_member_role_changed` | `team.member_add`, `team.member_remove`, `team.member_role_change` |
| `org_created`, `org_updated`, `org_deleted` | `org.create`, `org.update`, `org.delete` |
| `role_created`, `role_updated`, `role_deleted` | `role.create`, `role.update`, `role.delete` |
| `api_key_used` | `api_key.use` |
| `suspicious_activity` | `security.suspicious_activity` |

**Where it is applied.**

| Boundary | Direction | What |
|---|---|---|
| `taxonomy.action_name()` | write | every `emit_*` / `AuditEvent` built through the canonical service; `ComplianceEventType` stays the public event-log contract and is mapped here |
| `audit_rows.audit_row()` | write | the identity services (`IdentityAuditAction` constants) and the SLM's shared `UserService`; the one boundary for `audit_logs` rows |
| `AuditEntry.to_event()` (`services/audit_logger.py`) | write | the operation-audit adapter |
| `AuditFilter.action_set()` | read | `action` / `actions` filters match the canonical spelling plus every alias, in Redis (`matches`) and SQL (`store.where_clauses`), so rows stored before #18716 still count |
| `threat_detection/ingest.engine_action()` | read | canonicalises before translating to the analyzers' vocabulary; `config.update` becomes `system_configuration_change`, the only `InsiderThreatAnalyzer._HIGH_RISK_ACTIONS` name a bus event can reach (#19015 tracks the rest) |
| SLM `api/sso.py` health query | read | `spellings_of("auth.login")` instead of `"login"` |

The alias half of every read is permanent: stored `audit_logs` rows are never rewritten (owner decision
2026-11-21; the chain covers `action`, so a rewrite would break it), and code never rewrites them either. The SLM's own `slm_node_audit_logs` writers pass the
canonical literal directly (the `success` column carries the outcome).

**One backend login writes three `auth.login` rows (owner decision 2026-10-20, kept as distinct facts).**

| # | Writer | Records |
|---|---|---|
| 1 | `middleware/audit_middleware.py` path map | the HTTP attempt: every status, no actor yet |
| 2 | shared `UserService.authenticate` via `audit_row` | the credential verdict: user and org id, and the failure reason |
| 3 | `api/auth.py` `emit_compliance` | the session issued: feeds the admin event-log view (COMPLIANCE category) |

A logout writes rows 1 and 3. `auth_middleware.authenticate_user` (legacy file-user path, no production
caller) uses the same spelling.

**Not aliased, on purpose.**

* The SLM key-gate request decisions `api_key_request`, `api_key_rejected`, `api_key_refused_*` are not
  lifecycle events and stay out of `api_key.*`.
* Bare knowledge verbs (`create`, `delete`, `update`, `view`, `search`) are `AuditEventType` values, not
  aliases of `user.*` / `file.*`.
* Open-ended families are data, not members: `llm_command_parser:<event_type>`, `ai_line.<outcome>`,
  `execute_task_<task_type>`.

**Failures are told apart by `outcome`, never by action.** `login_failed` and `login_success` both map to
`auth.login` (as do `login_attempt` and `login_attempt_locked_account`). A failed login is an `auth.login`
row with a non-`success` `outcome`, so no consumer may filter failures by action alone; read `outcome`
(the SLM's own table carries it in the `success` column).

**Identity vocabulary (#19035).** `IdentityAuditAction` (`autobot_shared/user_management/models/audit.py`) stays
a public constant set of the shared package; `audit_row` canonicalises every value on write, so the stored
row is dotted with no call-site change. `auth.mfa`, `auth.lockout` and `auth.unlock` fall under the threat
ingest's `auth.` prefix, so an event carrying one that reaches ingest is classified for the authentication
analyzers; identity-service `audit_row` rows do not reach ingest yet (see the end of this section). `access.denied` deliberately stays
`api_request`: an RBAC denial is an authorization verdict by an authenticated caller, not a credential guess
the brute-force analyzer should count. Rows already stored under the old spellings are matched through
`spellings_of`; rewriting them waits for the approval queue (#17038).

**Guard and adding an action.** `repo_tests/audit_action_vocabulary_18716_test.py` scans the writer calls
(`audit_log`, `_audit_log`, `log_action`, `audit_row`, `AuditEvent(`, `create_audit_log`,
`audit_operation`, and the middleware path map) in the backend, the shared package and the SLM backend.
Every spelling must be an `AuditAction` value, an open-ended family, a legacy `IdentityAuditAction` value
passed to a boundary writer that maps it, or listed with a reason in
`repo_tests/audit_action_vocabulary_baseline_18716.py` (shrink-only).

To add an action: add the dotted member to `AuditAction` and write that. To retire an old spelling: add it
to `ACTION_ALIASES` with the canonical target. Do not add a baseline entry for a new action.

The identity services still insert `audit_row` rows in the caller's transaction, bypassing the Redis
projection and threat analysis; routing them through the bus needs a post-commit sink (#19014).

**Audit-first controls: one attempt/outcome helper (#21375).** A route that must be on the trail before it acts
writes an `attempted` row, acts, then writes an outcome row (`success`, `failed` or `denied`) linked to the
attempt by `metadata.attempt_id`. The one implementation is `services/audit/outcome.py`
(`record_audit_attempt`, `record_audit_outcome`): an unwritable attempt answers 503 and nothing is changed; an
unwritable outcome is logged with the `AUDIT_OUTCOME_MISSING` marker. Heartbeat controls call it directly; the
secret routes reach it through `api/secrets_audit.audit_secret_op`, whose other, attempt-less records stay
best-effort through `audit_log`. Outcome reasons are fixed strings or exception class names, never messages
(secret rows keep theirs in `details.reason`, heartbeat rows in `failure`).
`services/audit/outcome_test.py` fails when a route module writes an `attempted` row any other way.

## Data-move proposal (for the #17038 approval queue; not implemented)

1. Optional backfill for visibility: copy db-10 `audit:log:<date>` entries, `audit_log:global`,
   `autobot:event_log` and the knowledge `audit:*:<id>` bodies into `audit:unified`/
   `audit:category:*` in the canonical shape, so records from before the upgrade remain visible
   until they would have expired. Without it they are retained but unreadable for up to 90/365 days.
2. D4: `RENAME audit:testgaps:last_run`, `audit:dead_code:last_inventory`, `audit:claims:last_run*`,
   `audit:deferred_findings`, `audit:filing_status` to a `daemon:audit:` prefix, deployed together
   with the matching constant change in `workers/audit_tasks.py`.
3. D1: backfill the records already in the Redis projection (`audit:unified`) into `audit_logs`, so
   the system of record starts complete. Without it, the trail before the upgrade is only in Redis.
