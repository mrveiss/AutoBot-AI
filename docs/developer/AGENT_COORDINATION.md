# Agent Coordination Doctrine

> Read before adding a claim, a lock, a lease, or any "which agent owns this"
> state. This is a checklist, not a manual — if a rule needs more than two
> lines, the reasoning belongs in the linked issue.

Several agents work one project at once. Coordination is how they avoid
overwriting each other; it is **not** part of the event layer, which names
agent-to-agent coordination semantics as an anti-goal
([`EVENT_STATE_DOCTRINE.md`](EVENT_STATE_DOCTRINE.md)). Semantics live in
`autobot_shared/coordination/`; only the user-visible projection is published.

## Principles

1. **One claim registry.** `autobot_shared/coordination/work_claims.py` is the
   single place a resource scope is claimed. A second claim primitive is never
   the answer to a coordination problem — `services/task_claim.py` already
   exists for task identity, and #15957 decides whether they merge. A third is
   not open for discussion. A claim that must also fence another writer's data
   is the registry's `claim_fencing` (#23236), placed in that writer's database.

   Enforced since #16653 by `repo_tests/one_claim_registry_16653_test.py`: a
   `SET … NX` with a TTL, a `SETNX`, or a Lua acquire script outside the frozen
   exemption list fails CI. The list names the issue that introduced each
   allowed site and is shrink-only, so "this one is different" is an argument
   made in review rather than a discovery made later. Until then this principle
   was enforced by nothing — it was true in this document and unchecked in the
   tree.
2. **Every claim expires.** A lock that can outlive its holder turns one crashed
   agent into a permanently blocked project, which is worse than the collision
   it prevents. TTL plus renew, never an unbounded hold.
3. **A refusal names its holder.** `ClaimConflict` carries agent, task, mode,
   intent and expiry. A bare `False` leaves the loser with nothing to wait for,
   ask, or escalate.
4. **Reentrancy is keyed on `(agent_id, task_id)`.** An agent that deadlocks
   against itself is a defect in the primitive, not in the caller.
5. **Ownership is checked on release and renew.** Releasing another holder's
   claim is refused and logged: it means two agents disagree about who owns the
   work, which is the condition claims exist to surface.
6. **Coordination state is ephemeral by declaration.** `agent_work_claims` names
   Redis as its system of record in `store_authority.py`, with the reason. The
   durable record of work is the a2a `Task`.

## Scope grammar

`<kind>:<segment>/<segment>/...`, kinds `path`, `kb`, `device`, `project`,
`config`, `provider`, `cpu`, `queue`, `issue` — all nine of
`work_claims.VALID_KINDS`; `task` is deliberately absent and belongs to
`task_claim` instead. A claim covers its **subtree**, and prefixes are
segment-aligned:

- `path:a/b` covers `path:a/b/c.py`
- `path:a/b` does **not** cover `path:a/bc.py`
- `path:a/b` does **not** cover `kb:a/b` — a claim never spans two kinds

There is deliberately no `dir` kind. Two kinds over one namespace would need the
overlap rule to know that `dir` and `file` are the same namespace while `kb` and
`device` are not, and a rule with an exception table is the kind nobody applies
correctly at the next call site.

`issue:<number>` (#17091) is a GitHub issue, always a single segment — no
subtree. It is what AutoBot's own dev-loop participation claims before acting
on an issue, so it does not collide with an agent session already working the
same one; `autobot-backend/agents/dev_loop_issue_gate.py` is the first caller.
Not a `task` (Principle 1's `task` refusal is about task *identity*, which an
issue outlives), so `services/task_claim.py` is the wrong place for it.

**One registry for "who is working on issue N"** (#17098). Developer sessions keep a
machine-local ledger (claims for pr, branch, worktree, issue, task). For `issue` that ledger
is **not** a second registry: `work_claims` (`issue:<n>`) is the single source of truth and the
ledger writes through to it and reads holders back from it. The documented interface is
`autobot_shared/coordination/issue_claims.py`, run as
`python -m autobot_shared.coordination.issue_claims {claim|release|who|list}`; it prints one
JSON object and its exit code is the verdict (0 granted/free, 1 held by someone else with the
holder named, 3 registry unreadable). A session holds `agent_id=<ledger name>`,
`task_id=dev-ledger`; the dev loop holds `autobot-dev-loop`, so each refusal names the other.
Cross-refusal is therefore the registry's own conflict rule, not a second check that can drift.
Rules for the ledger side: call the CLI **before** writing any ledger-local state, treat every
exit other than 0 as a refusal (fail closed -- an unreadable registry never grants), and keep
pr, branch and worktree claims local. A session `--steal` of an `issue` claim is not supported:
the holder releases or the TTL (`AUTOBOT_ISSUE_CLAIM_SESSION_TTL_S`) lapses. The ledger script
is owner tooling outside this repo, so the owner applies the ledger-side change separately.
Until it is applied the ledger still holds issue claims locally and AutoBot cannot see them; the cross-refusal is tested at the registry
(`autobot-backend/tests/coordination/test_issue_claims.py`).

**The dev loop's action history** lives beside the claims, in the same keyspace
(`work_claims:actions:issue:<n>`, `autobot_shared/coordination/dev_loop_actions.py`).
A claim says who holds an issue *now* and disappears on release; this is what was
done to it and at what cost, including the attempts that never ran — an issue
skipped because another session held it, and an action the spend or rate budget
refused (#17091). A refusal that leaves no trace cannot be told apart from an
action nobody attempted, which is the distinction `MEASUREMENT_DISCIPLINE.md`
is about; `recent()` reads empty for an untouched issue and *raises* when Redis
is unreachable, so those two never look the same either. Writing an entry is
best-effort and returns `False` when it fails: the claim is already held by
then, so a failed audit write must not fail the work it describes.

**The Chroma collection write lease** (#20992) is this registry, scope `kb:chroma/<collection>`: every write
(`add`/`upsert`/`update`/`delete`) through a client from `get_chromadb_client` / `get_async_chromadb_client` holds a
SHARED claim for the write (`utils/leased_chroma.py`, `autobot_shared/coordination/collection_lease.py`), and the approved
empty-collection delete holds the EXCLUSIVE one, counts, and deletes only at zero. Writers wait (bounded) for a delete;
**writers fail open, the delete fails closed**: with Redis unreachable a writer proceeds without the lease and logs a
warning naming the collection (never data), while the delete (a live writer, an unreachable Redis or a lapsed lease)
means "did not run", so no delete can race a write during an outage. A lease lost while Redis is up is a real
conflict: the writer confirms it just before the Chroma call and raises `CollectionLeaseUnavailable` instead of
writing. Renewal is lazy (one shared thread, only for blocks outliving a third of the TTL). The writer's wait is a
blocking poll, so call the write from `asyncio.to_thread`; on a running event loop the wait raises instead of sleeping.
A new Chroma writer opens its client through those two functions; one that builds its own client bypasses the lease.

**The trainmaster role** is a `task` claim in the ledger: the trainmaster holds `task trainmaster` as a timed claim and renews it at each train build and landing, because `ledger beat` does not extend the expiry. `ledger who task trainmaster` answers whether one is active; PR-granularity rules that depend on it ([CLAUDE_REVIEW.md](CLAUDE_REVIEW.md#pr-granularity)) read that answer.

## Design tests

Any "no" needs a written justification in the issue.

- Can the holder crash without blocking the scope forever?
- Does a refusal tell the loser who holds it and why?
- Can the same `(agent, task)` re-enter its own scope without deadlocking?
- Is the claim's lifetime tied to the work, rather than to a fixed guess?
- Would a second agent see the same answer as the first? (Acquire is one Lua
  script for this reason — read-then-write in Python cannot promise it.)

## Contention: queue, ask, arbitrate

A refusal is the start of a negotiation, not the end of one (#15948).

- **Queue.** A refused agent joins the scope's waitlist. Position is join order,
  and re-joining as the same `(agent_id, task_id)` refreshes in place — a retry
  loop must not push an agent to the back of a queue it is already in.
- **Promotion is an invitation, not a grant.** Nothing computes whether a waiter
  *could* acquire; the waiter is told to retry and calls `try_acquire` itself.
  This is deliberate: that predicate already exists twice (`Scope.overlaps` and
  the acquire Lua) and needed an exhaustive test to keep the two in step. A
  third copy would need pinning to both. It also makes the multi-holder case
  correct for free — a path can carry several SHARED claims, so one release need
  not free it, and a waiter that retries simply fails and keeps its place.
- **Ask.** A requester may ask the holder to release early, on the holder's own
  a2a task channel. No new bus.
- **Silence means hold.** An unanswered yield resolves to a refusal. Treating no
  answer as consent would take a scope from a holder precisely when it is least
  able to object.
- **Arbitrate.** When two contenders must be compared, one pure function decides:
  priority, then who waited longer, then agent id. The last rule is arbitrary and
  that is the point — an arbitrary *stable* rule beats a fair *unstable* one,
  because two callers comparing the same pair must reach the same answer or they
  will both yield and the scope goes to nobody.

**Where each half lives.** The queue and the arbitration are in
`autobot_shared/coordination/claim_waitlist.py`; the notification is in
`autobot-backend/services/claim_yield.py`. The split is not stylistic:
publishing on the a2a channel needs the task manager, and `autobot_shared` must
not import from `autobot-backend`. It also leaves the queue testable with no
task manager and no running backend.

## Unlanded work: interest and stewardship

A claim frees when the task ends. The **change** does not land until its PR
merges, and between those two moments the scope is unclaimed but not safe
(#15987).

- **The branch holds the interest, not the session.** A session is not a durable
  holder — a 2026-09-07 census found 13 of 17 worktrees belonged to sessions that
  were offline or ended, and a session-keyed lock on any of them would have held
  its scope with nobody alive to release it. A branch's end condition, merged or
  closed, is externally observable.
- **A session is the branch's steward, and stewardship transfers.** Handing a
  branch on beats opening a parallel one: one branch carries the file forward,
  one PR touches it, one review sees the whole change.
- **An interest never refuses a claim.** Blocking on an open PR would serialise
  the fleet behind review. `acquire_aware` grants the claim and reports what else
  is in flight, so the second agent finds out before editing rather than at merge.
- **A handoff must be refusable.** One that could not be declined turns the
  batching *default* into a batching *requirement* and overrules the rule that
  independent or different-risk changes get separate PRs.
- **The chain is bounded.** Unbounded handoff recreates, inside one branch, the
  pile of unlanded work the worktree ceiling exists to prevent — and hides it,
  because a growing branch looks like progress.
- **No TTL decides this.** An interest ends when its branch does. `prune_closed_branches` takes
  the live-branch set from a caller with a GitHub client, because this package
  has none and must not grow one.

### Three relationships, three answers

| | Relationship | Answer |
|---|---|---|
| 1 | Disjoint scopes | Independent branches; claims keep them apart |
| 2 | Sequential overlap | Handoff — stewardship of the branch transfers |
| 3 | Interdependent | One branch, worked in turns |

Mode 3 cannot mean two agents editing one branch at once: `git worktree add`
refuses a branch already checked out elsewhere, and agents never share a
worktree. It means **ping-pong stewardship** — the lock alternates — or stacked
branches when the dependency is one-directional. Before entering mode 3, check
whether the dependency is one-directional (sequence it with a `blocked_by` edge)
or whether the two issues should have been one.

## Restart and resume

A machine restart wipes `/tmp` (every session's scratchpad) and ends every live
session. The branch is the record; everything else must reach durable storage
first. Owner rule 17 in [`OWNER_RULES.md`](OWNER_RULES.md). Procedure: #19452.

**Before a restart, each session:**

1. Commits and pushes every branch. Nothing stays local-only. Hook rules: [`OWNER_RULES.md`](OWNER_RULES.md) row 32. A branch whose push is blocked stays committed in a worktree under
   `$HOME`, and the resume note says so.
2. Checks every branch for local == origin and every worktree for an empty
   `git status --porcelain`, and records the result.
3. Copies whatever it still needs from its scratchpad (finished agent reports
   included) to one durable per-session folder under `$HOME`, and checks the copy.
4. Writes one **resume note** in its memory, indexed at the top of the memory
   index: open PRs with head and state, ledger claims, train slots, pending host
   evidence and the next step. The note is removed from the index once the
   session has resumed.
5. Leaves its ledger claims in place. Claims are keyed by session id, and a
   resumed session keeps its id.

**After the restart:**

1. Each session resumes from its resume note under the same ledger name. Its
   display name may differ; the ledger name is the identity.
2. **Liveness is activity, not age.** A session's tool use refreshes the
   heartbeat of every claim it owns. A claim counts as orphaned only when its
   owner shows no activity beat (`ledger who` reports `alive`, `idle Nm` or
   `no beat`). A display name that matches no live session is not evidence: on
   2026-10-25 a live session was read as orphaned for exactly that reason.
3. Orphaned worktrees are handled by the reaper, never swept by a person: clean
   and fully pushed trees are reaped. For dirty or unpushed trees, the reaper
   saves a verified snapshot to `$HOME` and raises an orphan event (live in the
   coordination tooling since 2026-10-25, #19452). A claim whose owner has made no
   activity beat for 6 hours no longer protects its tree. A takeover is an
   explicit `claim --steal` that names the snapshot. Nothing is discarded or
   committed on another session's behalf.
4. Monitors and background waits do not survive a restart, so they are re-armed.
   Subagents are gone too; their pushed branch is the record, and the parent
   re-dispatches what is left.

## Anti-goals

This layer does **not** provide:

- Distributed transactions, or a substitute for database constraints.
- Enforcement on its own. Layer 1 is advisory by contract; #15950 is what makes
  declared write sites acquire before they write.
- Negotiation. Waitlist, yield and arbitration are #15948.
- A second event bus. The projection of who holds what is #15949, on the
  existing bus and existing channels.

## See also

- [`EVENT_STATE_DOCTRINE.md`](EVENT_STATE_DOCTRINE.md) — why the projection, and
  not the semantics, belongs on the bus
- [`ARCHITECTURE_EXCEPTIONS.md`](ARCHITECTURE_EXCEPTIONS.md) — for a deliberate
  deviation from any rule above
