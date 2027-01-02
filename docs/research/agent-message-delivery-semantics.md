# Agent message delivery semantics: cursor-based wait, no-skip reads, communication policy

## Source Analysis: a dependency-free agent messaging server (research group, 2026)

### What It Is
A single-package server + agent-first CLI giving a team of AI agents channels, direct/group chats, threads,
mentions, attachments, read cursors and receipts, with a read-only live/replay viewer for humans and a harness that
runs coding-agent teams in configurable topologies (flat, lead, owner/single-integrator, phased, testers).
v0.1-level research artifact with a precise written contract and test suite.

### Architecture & Key Patterns
- One process owns one data dir (OS `flock` lease, never unlinked).
- Per-chat append-only JSONL logs; membership/edit/reaction events in the same log; message id = chat id + sequence,
  so a read cursor is one integer. In-memory index rebuilt on start.
- Long-poll `wait` that starts from the reader's cursor; messages count read only after the client confirms on its
  next request — a killed wait confirms nothing and is redelivered (at-least-once).
- A filtered read marks read only up to the first unread message it did not show (no decoy-induced skip).
- Server-issued tokens; operator token is not a user; view-only token.
- Policy as data: action→roles table, `contacts` (who may message whom), `posters` (channels only named users may
  post to), `history: while_member`.

### Notable Implementation Details
- Agent-written text rendered with control chars and bidi marks as escapes.
- Per-user in-flight request cap, slowloris deadlines, disk reserve, attachment quota.
- Content-addressed blobs behind random attachment ids (no existence oracle); atomic, zip-slip-safe unpack.
- Crash-safe in-place redaction via a journal.

### Strengths
- Delivery semantics thought through end to end; plain-file runs are greppable and gradable.

### Weaknesses / Limitations
- Single process / single host, no HA; stdlib HTTP ceiling ~2,000 req/s; no index for search; free-text
  coordination with no typed claims/approvals; read receipts are not "what the agent saw".

### Visible vs Hidden Metrics
- **Visible:** zero deps; tens of thousands of msgs/s (self-reported).
- **Hidden:** a second messaging system and system of record to operate; SPOF; coordination semantics pushed into
  prompts.
- **Weighing:** adopt the semantics, not the server.

## AutoBot Comparison (focus: dev ledger + Company OS)

All AutoBot evidence read from `origin/main` on 21.12.2026. Two "ledgers" exist: the **dev ledger**
(source in the dev-skills repo `scripts/ledger`, Redis-backed: claims, PR state, holds,
`lg:events` stream) and the **in-product agent ledger** (`autobot_shared/coordination/ledger_*.py`, #18391/#18632),
plus in-product peer messaging (`autobot-backend/protocols/peer_inbox.py`, `idle_notice.py`, `agent_presence.py`,
umbrella #16946).

### Headline
The reference work's value to us is its **delivery semantics**, not its server. All three AutoBot message paths are
**at-most-once**, and each loses messages in a specific, reproducible way:

| Path | How a message is lost | Evidence |
|---|---|---|
| Dev ledger `watch` | Starts at `$` (now), no cursor: every event between two `watch` runs (Monitor restart, session restart) is never seen | `ledger:cmd_watch` — `last = "$"`; `xread({STREAM: last}, block=30000)` |
| In-product peer inbox | In-memory list; `drain()` empties before the recipient's turn uses it — a turn that crashes after drain loses it; a process restart loses every queued message; list unbounded | `peer_inbox.py:PeerInbox.drain` — `drained, self._entries = self._entries, []`; docstring "inboxes are not persisted or cross-process" |
| Company OS comment/mention wake | Wake is **skipped** when the agent already has a QUEUED/RUNNING run, and nothing re-wakes it later; the comment sits unread until something else wakes the agent | `llc/scheduler/event_wake.py:66-68` — `if active is not None: logger.info("Event wake skipped ...") ; return None`; `git grep -iE 'rewake\|pending_wake\|deferred_wake\|missed_wake' -- autobot-backend/llc` → 0 hits |

### What We Can Adopt

1. **Per-agent read cursor + cursor-based wait (at-least-once delivery).**
   the reference work: wait starts from the reader's cursor, not "now"; messages count read only after the client confirms on
   its next request; a killed wait confirms nothing → redelivered.
   - *Applies to:* dev ledger `cmd_watch`/`cmd_events` (store a per-name last-seen stream id in `lg:cursor:<name>`,
     start `XREAD` from it, advance after print+flush — or a Redis consumer group with `XACK`);
     Company OS `event_wake.py` (a mention/comment that hits a busy agent sets a durable "pending wake", and the
     run's completion path, or another durable dispatcher, starts the pending run: nothing else may be scheduled);
     `peer_inbox.py` (persist the entries, since the list is in memory only; then `drain` → `pending` +
     `ack(message_id)` after the turn consumes it).
   - *Audit:* `git grep -iE 'unread|last_read|read_cursor|seen_at|mark_read|read_receipt' -- autobot-backend/llc
     autobot-frontend/src/components/llc autobot-frontend/src/views` → only unrelated hits ("unread PIPE",
     "unreadable"); `git grep -E 'xread|xadd' -- autobot-backend/llc` → 0; ledger source read in full for
     watch/events.
   - *Visible:* no lost coordination events; an agent busy when mentioned still gets the mention.
   - *Hidden:* one more piece of state per agent (cursor); at-least-once means consumers must tolerate a duplicate
     (ids exist: stream ids, `message_id`, comment ids — so dedupe is cheap).
   - *Verdict:* **adopt** — three independent at-most-once paths are one defect class (lost-message-on-busy/restart);
     fix once as a class. Effort: moderate (three call sites, one pattern).

2. **Read marking never skips past an unshown message.** A filtered read marks read only up to the first unread
   message it did not show, so a sender can't make an agent miss a message by writing a decoy that matches a filter.
   - *Applies to:* the cursor in (1), wherever an agent's context builder filters comments (e.g. by mention) before
     advancing. *Audit:* no cursor exists yet (see 1), so this is a design constraint on (1), not a separate change.
   - *Verdict:* **adopt as an AC of (1)**. Effort: trivial once (1) exists.

3. **Communication policy as data: `contacts` (who may message whom) and `posters` (channels only named roles may
   write).**
   - *Applies to:* Company OS `services/work_item_service.py:add_comment` / `api/agent_api.py:post_comment` (today
     only `assert_item_in_company`), using the existing org hierarchy `services/reporting_line.py` and role table
     `org_role_authority.py` rather than a new policy store.
   - *Audit:* `add_comment` → `wake_for_comment` with no role check; `reporting_line.py` is not consulted on any
     comment/mention path; `git grep -i 'notification_level|mentions_only|mute' -- autobot-backend/llc` → 0.
     Related, not a duplicate: #16950 (confused deputy — no per-peer identity in in-product peer messaging).
   - *Visible:* an org chart that actually constrains who can task whom; a "results" item only a verifier role can
     write to.
   - *Hidden:* any agent can today @mention any other agent in the company and wake it, which is also how teams
     self-organise — a deny-by-default contact map would break existing templates. Must default open, opt-in per
     company.
   - *Verdict:* **adopt-with-conditions** (default open; "posters" first, since a verifier-only results lane is the
     concrete need; contacts later). Effort: moderate.

4. **Hostile-text rendering between agents: control chars + bidi overrides shown as escapes.**
   - *Applies to:* `autobot_shared/prompt_rules.py` `_INVISIBLE_CHARS` / `frame_untrusted_block` (used by
     `llc/adapters/heartbeat_prompt.py:154`), and any CLI/terminal echo of agent text (dev ledger `fmt()` prints
     event fields raw).
   - *Audit:* `prompt_rules.py:55` `_INVISIBLE_CHARS = "­͏​-‏⁠﻿"` — **not**
     U+202A–202E or U+2066–2069. The class *already exists* elsewhere, three times:
     `knowledge/query_sanitizer.py:269` (`[‪-‮⁦-⁩]`),
     `autobot_shared/security/redaction.py:108` `_UNSAFE_LOG_CHARS` (C0/C1 + U+2028/9 + bidi),
     `security/unicode_normalization.py:45` `LOCALE_FORMAT_CHARS` (plus `scripts/research/safe_clone.py:257`).
     None is on the Company OS comment → heartbeat-prompt path (`add_comment` stores `body` as given; prompt framing
     uses `_INVISIBLE_CHARS`). Prior related closed work: #16354.
   - *Delta:* not a new sanitizer — **wire the existing canonical class** into `frame_untrusted_block` / the
     heartbeat prompt, and pick one home for the bidi/control-char set (today 4 copies = a fork class; see
     `REDACTION_BOUNDARY.md` for which redactor owns it).
   - *Visible:* closes a Trojan-Source-style reordering channel between agents.
   - *Hidden:* none material; must apply at render/prompt-build time, never rewrite stored text.
   - *Verdict:* **adopt (wiring + consolidation)**. Effort: trivial–moderate.

5. **"What had agent X read at time T", reconstructed from cursor-advance lines.**
   - *Applies to:* Company OS replay (`models/replay_log.py:LLCRunReplayLog.inputs_snapshot` already captures what a
     run was *given* at start). Once (1) logs cursor advances, mid-run comment consumption becomes auditable too.
   - *Verdict:* **adopt as a follow-on of (1)**, not standalone; low priority. Effort: trivial after (1).

6. **Single-writer team topology ("owner" config: one agent alone pushes; helpers send patches via a second
   remote) and phased spec-then-build.**
   - *Applies to:* Company OS `built_in_templates/software-team.json`, `services/workspace_lease.py`.
   - *Audit:* `git grep -iE 'only one agent|single writer|merge_lock|push_lock' -- autobot-backend/llc` → 0;
     template has architect/developer/code_reviewer/qa, reviewer has no write tool, no push/merge role. Plan ladder
     G1–G7 (`services/company_os/plan_gate.py:STATUS_LADDER`) already covers spec-before-build for plans.
   - *Visible:* fewer merge collisions in multi-agent coding teams (this is exactly our own dev rule
     "same file ⇒ one PR, one agent" and the coordinator-lands-all model).
   - *Hidden:* the owner becomes a throughput bottleneck and SPOF; the source publishes benchmark results but I
     did not verify which topology wins.
   - *Verdict:* **adopt-with-conditions** — as an optional template ("single integrator") not a default.
     Effort: moderate.

### Rejected by hidden metrics
- **Running the reference work itself (or a clone) as AutoBot's agent bus.** A second messaging system with its own tokens,
  data dir, file-based system of record outside Postgres, single-process SPOF, and a 191 KB viewer to own. Conflicts
  with `EVENT_STATE_DOCTRINE.md` ("One bus", state over notification) and `store_authority.py` (`llc_work` →
  Postgres). Rejected.
- **Channels/DMs/threads as a general chat surface for agents.** Company OS deliberately coordinates through typed
  work items, comments, decisions and approvals; free-text chat moves coordination into prompts (unauditable).
  Missing *threading on comments* is a small gap (no parent column on `LLCWorkItemComment`), not a reason for chat.
- **Client-side `--where` Python expressions.** Agents already have typed API filters; an expression sandbox is
  attack surface for no clear gain.

### What We Already Do Better
- **Identity.** Company OS issues ephemeral run-scoped API keys (`scheduler/run_key.py:issue_run_key`), SHA-256
  lookup (`middleware/agent_auth.py`), identity from the verified caller never the body
  (`api/_handoff_identity.py`). The reference work's long-lived per-user token is weaker (rotation is manual).
  *But the dev ledger is weaker than both:* `ledger iam <name>` is self-declared and `--as NAME` acts as anyone —
  acceptable on a single-user dev box, worth noting (#18817 covers the per-process identity side).
- **Claims and fairness.** `autobot_shared/coordination/work_claims.py` (TTL + renew, holder-named refusals,
  reentrancy on `(agent_id, task_id)`), `claim_waitlist.py`, `run_progress.py` (renew only on progress) — the reference work
  has no claim concept at all. One-active-run-per-agent + budget gate (`scheduler/dispatch_gate.py`) bounds
  per-agent load more meaningfully than request counts.
- **Unreadable ≠ empty.** `ledger_read.py` / `ledger_http.py` raise `LedgerUnreadable` → 503, never an empty list.
- **Tenancy and enumeration resistance.** `peer_inbox.py:RecipientNotAddressableError` and `yield_ask.py` give one
  answer for "doesn't exist / other tenant / external" — same idea as The reference work's private-channel-as-nonexistent,
  already in place.
- **Durable history of work.** Comments live in Postgres (`llc_work_item_comments`), activity log is append-only
  (`services/activity_log.py`), run inputs are snapshotted for replay.
- **Prompt-injection framing.** `frame_untrusted_block` + forged-marker neutralisation goes further than
  The reference work's terminal escaping (which does not address model-level injection at all).

### Gaps & Opportunities (prioritised)
1. **At-most-once delivery class** (Adopt 1+2) — three sites, one fix pattern. Highest impact: in Company OS a
   mention to a busy agent is silently dropped today. Fits under umbrella #16946; Company OS heartbeat delivery
   #16992 is open and should be built cursor-based from the start.
2. **Bidi/control-char class not applied to agent-to-agent text; 4 copies of the class** (Adopt 4) — security,
   wiring + consolidation.
3. **Agent API can't read comment history** — `api/agent_api.py` has `POST /agent/comments` and no GET; an agent
   only sees comments injected at run start. Prerequisite for a cursor-based context ("comments since my cursor").
4. **Communication policy (posters, then contacts)** (Adopt 3).
5. **No write-path rate limit on comments/mentions** — `git grep 'limiter|slowapi|RateLimit'` over
   `agent_api.py`, `middleware`, `work_items.py` → 0; mention fan-out cap (`MAX_MENTIONS_PER_TEXT = 10`) is the only
   bound. A looping agent can flood a work item. Low-moderate.
6. **Single-integrator team template** (Adopt 6) — optional.
7. **Threaded comments** (parent column) — low.

### Specific Code/Files Affected
| File | Change |
|---|---|
| `scripts/ledger` (dev-skills repo) `cmd_watch`, `cmd_events` | Persist per-name last-seen `lg:events` id; start `XREAD` from it; advance after flush |
| `autobot-backend/protocols/peer_inbox.py` `PeerInbox` | `drain()` → `pending()` + `ack(ids)` after consumption; bound the list |
| `autobot-backend/llc/scheduler/event_wake.py` `_wakeable_slug` / `wake_agent` | Busy agent → record pending wake (durable), consumed at run completion or next run start |
| `autobot-backend/llc/api/agent_api.py` | `GET /agent/comments?work_item_id&after=<cursor>` |
| `autobot-backend/llc/models/work_item.py` + migration | Per-agent comment cursor (or reuse run context snapshot as the cursor's evidence) |
| `autobot_shared/prompt_rules.py` `_INVISIBLE_CHARS` | Reuse the canonical bidi/control class (one home, of the 4 copies) at prompt build |
| `autobot-backend/llc/services/work_item_service.py` `add_comment` | Optional posters/contacts check via `reporting_line.py` / `org_role_authority.py` |
| `autobot-backend/llc/built_in_templates/` | Optional single-integrator software-team template |

### Not looked at
`services/handoff.py` body, `services/board.py`, `routines.py`, `workflows.py`, `templates.py`, `roles.py`,
`company_teams.py` body, `autobot_agent_adapter.py`, `CeoChatView.vue`. The reference work's own team-topology
benchmark results were not verified.

## Linked issues

- #23548 bug(agents): agent messages are delivered at most once — a mention to a busy Company OS agent is dropped, peer-inbox drain loses on failure or restart
- #23549 feat(company-os): communication policy as data — roles allowed to comment on an item, opt-in rules on who may mention whom
- #23550 security(agents): agent-to-agent text reaches prompts with bidi and control characters intact — wire the one canonical unsafe-character class (4 copies today)
