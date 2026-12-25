# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Skill Distillation Scheduler (Issue #12809)

The missing trigger for the extraction pipeline delivered in #4338: a periodic
pass that reads conversations finished since the last run and feeds them through
``SkillExtractor`` -> ``SkillProposer``.

Two properties this scheduler is built around:

*Leader-elected.* Extraction calls an LLM and proposes to the SLM. If every
worker ran the pass, each would propose the same skill from the same
conversation. One elected leader runs it; the rest stay idle. Same Redis
SETNX-with-TTL-lease scheme the connector scheduler uses.

*Durable cursor.* The cursor advances past a conversation only after its
proposal call has returned. A crash mid-pass leaves the cursor on the last
conversation that actually completed, so everything after it is re-offered on
the next run — bounded re-work, never a silently skipped conversation.

Never on the chat request path: extraction is an LLM round-trip and must not add
turn latency.
"""

import asyncio
import math
import os
import time
from datetime import datetime
from typing import Any, Dict, List

from autobot_shared.env_utils import env_flag, env_int
from autobot_shared.leader_lease import LeaderLease
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value
from chat_history.message_schema import as_llm_messages

from .skill_extractor import SkillExtractor
from .skill_proposer import SkillProposer

logger = get_logger(__name__)

# Ships inert. Enable deliberately once the LLM cost of an hourly pass is accepted.
DISTILLATION_ENABLED = env_flag("AUTOBOT_SKILL_DISTILLATION_ENABLED", False)
DISTILLATION_INTERVAL_S = env_int("AUTOBOT_SKILL_DISTILLATION_INTERVAL_S", 3600)
# Bounds the LLM spend of any single pass; the remainder is picked up next run
# because the cursor only advances over conversations actually processed.
MAX_SESSIONS_PER_RUN = env_int("AUTOBOT_SKILL_DISTILLATION_MAX_SESSIONS", 10)
# A conversation shorter than this cannot contain a workflow worth extracting;
# SkillExtractor rejects it anyway, so skip it before paying for the load.
MIN_MESSAGES_TO_DISTILL = env_int("AUTOBOT_SKILL_DISTILLATION_MIN_MESSAGES", 4)
# #13695: idle-flush. Distillation was purely clock-bound, so a session ending at
# 09:00 waited for the small hours before anything depending on distilled output
# — the essential story, proposed skills — stopped being stale. When a pending
# conversation has been quiet this long, run the pass now instead of waiting out
# the interval.
#
# Deliberately ONE knob. The source design this came from also has a debounce
# delay and a min/max interval band; those are excluded by #13695 and must stay
# excluded until #13251 makes recall quality measurable. Interacting constants
# with no metric to tune against is how that design ended up unable to tell
# whether its memory layer helped.
IDLE_FLUSH_S = env_int("AUTOBOT_SKILL_DISTILLATION_IDLE_FLUSH_S", 900)

# #14255: how many consecutive failures on the SAME conversation before the pass
# stops waiting for it and moves on. Stopping is right for a transient fault --
# an extractor timeout, a proposer blip -- where the next run succeeds and
# nothing is lost. It is wrong for one that cannot heal: a corrupted history file
# or a rotated decryption key re-sorts to the front of an oldest-first queue
# every run, so the cursor never advances and every newer conversation starves
# behind it, with silence as the only symptom.
#
# The distinction is repetition, not error type. An exception class cannot tell
# you whether the next attempt will work; N attempts can.
MAX_CONSECUTIVE_FAILURES = env_int("AUTOBOT_SKILL_DISTILLATION_MAX_FAILURES", 3)

# Long enough that a session failing once a pass keeps its count across the gap
# between runs, short enough that a counter for a session nobody retries expires
# instead of accumulating forever.
_FAILURE_TTL_S = env_int("AUTOBOT_SKILL_DISTILLATION_FAILURE_TTL_S", DISTILLATION_INTERVAL_S * 24)

_REDIS_DB = "knowledge"
_LEADER_KEY = "skills:distillation:leader"
_CURSOR_KEY = "skills:distillation:cursor"
_FAILURE_KEY_PREFIX = "skills:distillation:failures:"


def _decode(value: object) -> str | None:
    """Decode bytes to str; pass through str and None."""
    text = decode_redis_value(value)
    return text if isinstance(text, str) else None


def _iso_to_epoch(value: object) -> float | None:
    """Earliest instant a naive-local ISO timestamp could name, or None if unusable.

    Reached only for a legacy cursor and for entries from a producer that predates
    ``updatedAtEpoch``. A naive string carries no offset, and inside a DST-repeated
    hour it names **two** instants. ``fold`` selects between them, so taking the
    minimum resolves the ambiguity in the only safe direction: a cursor that reads
    slightly early costs a bounded re-distillation, while one that reads late skips
    conversations permanently and silently — the defect this module fixes.

    Outside the repeated hour both folds agree and this is exact.

    It is still resolved in the *process* timezone, so a deployment that changes
    its TZ between writing and reading a legacy cursor shifts by the offset delta,
    which no local-time parse can recover. That exposure predates this fix,
    applies only to the one-off migration, and ends once the cursor is rewritten
    in epoch form.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return min(parsed.replace(fold=0).timestamp(), parsed.replace(fold=1).timestamp())


def _entry_epoch(entry: Dict[str, Any]) -> float | None:
    """Unambiguous ordering key for one session-listing entry (#13948)."""
    epoch = entry.get("updatedAtEpoch")
    if isinstance(epoch, (int, float)) and not isinstance(epoch, bool):
        return float(epoch)
    return _iso_to_epoch(entry.get("updatedAt") or entry.get("lastModified"))


def _cursor_to_epoch(raw: object) -> float | None:
    """Read the cursor in either format — epoch seconds, or a legacy ISO string.

    The stored cursor is durable in Redis, and resetting it re-distils the whole
    corpus at real LLM cost. So a legacy value is migrated, never dropped.

    A legacy value is resolved to the **earliest** instant it could name (see
    ``_iso_to_epoch``), because an over-estimate skips conversations permanently
    and silently — the very defect this module fixes — while an under-estimate
    costs a bounded re-distillation. Bounded re-work, never a silent skip.
    """
    if raw is None:
        return None
    try:
        value = float(raw)  # current format
    except (TypeError, ValueError):
        migrated = _iso_to_epoch(raw)  # pre-#13948 format
        if migrated is None:
            logger.warning(
                "Skill distillation: unreadable cursor %r — treating as a first run, "
                "which re-distils the corpus once",
                raw,
            )
            return None
        logger.info("Skill distillation: migrating legacy cursor %r to epoch %s", raw, migrated)
        return migrated
    if not math.isfinite(value):
        # nan compares False against everything, so a nan cursor silently turns
        # the gate into a no-op: every conversation looks pending, every run.
        logger.warning("Skill distillation: non-finite cursor %r — treating as a first run", raw)
        return None
    return value


class SkillDistillationScheduler:
    """Periodically distils finished conversations into proposed skills."""

    def __init__(self, extractor: SkillExtractor | None = None, proposer: SkillProposer | None = None) -> None:
        """Initialize with injectable extractor/proposer for testing."""
        self._extractor = extractor
        self._proposer = proposer
        # GH#12835: leader election lives in autobot_shared.leader_lease, shared
        # with the connector scheduler. Only the key and database are ours.
        self._lease = LeaderLease(key=_LEADER_KEY, database=_REDIS_DB, label="Skill distillation")
        self._task: asyncio.Task | None = None
        # #13695: the chats-directory mtime the last idle flush fired against.
        # The next one requires *new activity* since then, which is what stops a
        # conversation the pass cannot get past re-triggering `run_once` every
        # leader cycle. Deliberately not the cursor: `_read_cursor` returns None
        # for a first run AND for any Redis fault, so a cursor-based guard is
        # inert precisely when the cursor also cannot advance — the 10s spin,
        # conditioned on an outage instead of a stuck session.
        self._last_idle_flush_mtime: float | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> bool:
        """Spawn the leader-election loop. Returns False when the job is toggled off.

        GH#12820: the operator toggle is authoritative; ``DISTILLATION_ENABLED`` remains
        as a deploy-time force-on so an environment can opt in without touching Redis.
        """
        if not await self._enabled():
            logger.info("Skill distillation is toggled off; not starting")
            return False
        if self._task is not None and not self._task.done():
            logger.warning("Skill distillation scheduler already running")
            return True

        self._task = asyncio.create_task(self._leader_loop(), name="skill-distillation-leader")
        logger.info("Skill distillation scheduler started (interval: %ds)", DISTILLATION_INTERVAL_S)
        return True

    async def stop(self) -> None:
        """Cancel the loop and release leadership so another worker can take over."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        await self._lease.release()
        logger.info("Skill distillation scheduler stopped")

    # ------------------------------------------------------------------
    # Leader election
    # ------------------------------------------------------------------

    async def _enabled(self) -> bool:
        """Is this job toggled on? (GH#12820)

        ``DISTILLATION_ENABLED`` is an env-level force-on. Otherwise the operator
        toggle decides, falling back to the registry default — so flipping the switch
        takes effect on the next cycle with no restart.
        """
        if DISTILLATION_ENABLED:
            return True
        from services.scheduler_toggles import is_scheduler_enabled

        return await is_scheduler_enabled("SkillDistillationScheduler")

    async def _leader_loop(self) -> None:
        """Hold or acquire the lease; run one distillation pass per cycle while leader."""
        elapsed = DISTILLATION_INTERVAL_S  # run immediately on becoming leader
        while True:
            try:
                # Re-checked every cycle, not just at startup: an operator turning this
                # off must stop the work without needing a restart. The loop keeps
                # running (and keeps the lease honest) so re-enabling also needs no restart.
                if not await self._enabled():
                    await asyncio.sleep(self._lease.poll_s)
                    continue
                await self._lease.update_leadership()
                # #13695: the interval remains the backstop — a session that never
                # goes idle, or a worker that dies mid-flush, must still be swept.
                # Idle-flush only makes the pass happen *sooner*; it runs the same
                # run_once, under the same lease, against the same cursor, so a
                # race with the interval cannot double-process or skip.
                if self._lease.is_leader and (elapsed >= DISTILLATION_INTERVAL_S or await self._has_idle_pending()):
                    await self.run_once()
                    elapsed = 0

                sleep_for = self._lease.refresh_s if self._lease.is_leader else self._lease.poll_s
                await asyncio.sleep(sleep_for)
                elapsed += sleep_for
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("Skill distillation leader loop error: %s", exc)
                await asyncio.sleep(self._lease.poll_s)

    # ------------------------------------------------------------------
    # Distillation pass
    # ------------------------------------------------------------------

    async def run_once(self) -> Dict[str, Any]:
        """Distil every conversation finished since the cursor.

        Returns a summary of the pass: sessions seen, sessions distilled, and the
        skill names proposed.
        """
        cursor = await self._read_cursor()
        pending = await self._select_pending_sessions(cursor)
        if not pending:
            logger.debug("Skill distillation: no conversations since cursor %s", cursor or "(start)")
            # `quarantined` is present on BOTH paths: a caller reading
            # result["quarantined"] must not KeyError on the empty pass, which is
            # the common case.
            return {"sessions_seen": 0, "sessions_distilled": 0, "proposed": [], "quarantined": 0}

        distilled, proposed, quarantined = await self._distil_pending(pending)

        logger.info(
            "Skill distillation pass: %d/%d conversations distilled, %d skills proposed, %d quarantined",
            distilled,
            len(pending),
            len(proposed),
            quarantined,
        )
        # `quarantined` is in the summary, not only the log: a caller counting
        # pass outcomes must be able to see that conversations were skipped
        # rather than infer it from an unchanged `sessions_distilled` (#14255).
        return {
            "sessions_seen": len(pending),
            "sessions_distilled": distilled,
            "proposed": proposed,
            "quarantined": quarantined,
        }

    async def _distil_pending(self, pending: List[Dict[str, Any]]) -> tuple[int, List[str], int]:
        """Distil each pending conversation in order, advancing the cursor as it goes.

        Stops at the first conversation whose proposal did not land rather than
        skipping it — advancing past a failed session would drop it permanently.

        #14255: unless it has now failed ``MAX_CONSECUTIVE_FAILURES`` times, in
        which case it is quarantined and the pass moves on. Waiting forever for a
        conversation that cannot be read is not patience, it is a queue that
        never drains.
        """
        proposed: List[str] = []
        distilled = 0
        quarantined = 0
        for session in pending:
            names = await self._distil_session(session)
            if names is None:
                if not await self._should_quarantine(session["id"]):
                    break
                quarantined += 1
                # Clear the count as well. Left at the threshold, a conversation
                # that resurfaces later — the queue is keyed on updated_at, so an
                # edited one does — would re-quarantine on its FIRST new failure,
                # which is the opposite of "N failures is evidence, one is not".
                await self._clear_failures(session["id"])
                await self._write_cursor(session["updated_at"])
                continue
            await self._clear_failures(session["id"])
            proposed.extend(names)
            distilled += 1
            await self._write_cursor(session["updated_at"])
        return distilled, proposed, quarantined

    async def _should_quarantine(self, session_id: str) -> bool:
        """Record a failure for *session_id* and report whether to move past it.

        Returns False on a Redis failure: without a durable count there is no
        evidence the conversation is unrecoverable, and skipping one that is
        merely unlucky drops it permanently. The pass stops, which is the
        pre-#14255 behaviour and the safe direction.
        """
        redis = await get_async_redis_client(database=_REDIS_DB)
        if redis is None:
            return False
        key = f"{_FAILURE_KEY_PREFIX}{session_id}"
        try:
            failures = int(await redis.incr(key))
            await redis.expire(key, _FAILURE_TTL_S)
        except Exception as exc:
            logger.warning("Skill distillation could not record a failure for %s: %s", session_id, exc)
            return False

        if failures < MAX_CONSECUTIVE_FAILURES:
            logger.info(
                "Skill distillation: conversation %s failed (%d/%d) — pass stops, will retry",
                session_id,
                failures,
                MAX_CONSECUTIVE_FAILURES,
            )
            return False

        # Loud on purpose. A silent skip would reinstate the defect #14247
        # removed -- a conversation reported as handled when it was not -- one
        # level up, at the scheduler instead of the loader.
        logger.warning(
            "Skill distillation: quarantining conversation %s after %d consecutive failures. "
            "It will not be distilled and the pass will continue past it. "
            "Investigate the conversation itself — this is not a transient fault (#14255).",
            session_id,
            failures,
        )
        return True

    async def _clear_failures(self, session_id: str) -> None:
        """Forget a session's failures once it succeeds.

        Without this the counter is cumulative rather than consecutive, and a
        conversation that fails intermittently over months eventually crosses the
        threshold despite always recovering.
        """
        redis = await get_async_redis_client(database=_REDIS_DB)
        if redis is None:
            return
        try:
            await redis.delete(f"{_FAILURE_KEY_PREFIX}{session_id}")
        except Exception as exc:
            logger.debug("Skill distillation could not clear failures for %s: %s", session_id, exc)

    async def _distil_session(self, session: Dict[str, Any]) -> List[str] | None:
        """Extract and propose for one conversation. ``None`` means the pass must stop."""
        session_id = session["id"]
        try:
            history = await self._load_history(session_id)
            if history is None:
                # Unreadable, not empty. Stop the pass rather than advance past
                # a conversation nobody has looked at.
                return None
            if len(history) < MIN_MESSAGES_TO_DISTILL:
                return []
            skills = await self._get_extractor().extract_skills(history, self._list_existing_skills())
            if not skills:
                # A conversation that taught nothing reusable is a correct outcome,
                # and still counts as processed — the cursor moves past it.
                return []
            result = await self._get_proposer().propose_skills(skills, session_id=session_id)
            return list(result.get("proposed", []))
        except Exception as exc:
            logger.error("Skill distillation failed for conversation %s: %s", session_id, exc)
            return None

    async def _corpus_idle_for(self) -> float | None:
        """Seconds since any conversation was last written, or None if unknown.

        Deliberately the **directory mtime**, not a parsed timestamp:

        * Timezone-free. `session_listing.py` emits naive local time (#13856),
          which read back as UTC makes an ISO-derived idle age negative east of
          UTC and — worse — inverts west of it, reporting a session someone is
          actively typing into as long-idle. Epoch floats cannot express that
          bug.
        * O(1). One `os.stat` per leader cycle instead of reading and parsing
          every chat file (measured 1.5s at 1000 conversations).
        * Cannot be hidden by truncation. The directory mtime is the newest
          activity across *all* sessions, so a capped listing cannot miss an
          active one.

        This is sound only because the normal save is atomic — `file_io.py`
        writes a temp file into the same directory and `os.replace`s it, two
        dir-entry mutations per save. Verified empirically; a plain in-place
        content write does NOT bump the parent, and this signal would silently
        never fire. Check that before changing the save path.

        Known writes that do NOT bump it, so the idle clock can run during them:

        * `session.py:424` — the direct-write fallback when `_atomic_write`
          raises. Degraded path, but the one where a flush during an active
          conversation becomes possible.
        * `session.py:795` / `:881` — in-place rename/metadata updates. These
          bump the *file* mtime, which `list_sessions_fast` reports as
          `updatedAt`, so renaming an old chat makes it pending again without
          resetting the idle clock — it is re-distilled on the next flush.
        * `api/terminal_handlers.py` transcript appends (`mode="a"`).

        And writes that bump it WITHOUT user activity, delaying a flush rather
        than causing a false one: the dedup re-save in
        `session.py:_process_loaded_messages` (reached from distillation's own
        read), `memory.py:_cleanup_old_session_files`, orphan-session creation
        in `session_listing.py`, and the `uploads/` retention purge.

        None of these makes the signal unsafe — the interval backstop still
        sweeps everything — but they are why this is a *hint to run sooner*
        rather than an authoritative activity log.
        """
        mtime = await self._chats_mtime()
        if mtime is None:
            return None
        return max(0.0, time.time() - mtime)

    async def _chats_mtime(self) -> float | None:
        """Directory mtime of the chats corpus, or None when it cannot be read.

        Logged on the None path rather than returning silently: a wrong or
        missing path leaves idle-flush permanently inert, which is the same
        *class* of failure as #13856 — a feature that quietly does nothing —
        and the relative default (``data/chats``) makes it CWD-dependent
        (#13149).
        """
        manager = await self._get_chat_history_manager()
        if manager is None:
            return None
        resolve = getattr(manager, "_get_chats_directory", None)
        if resolve is None:
            logger.warning("Idle-flush disabled: chat manager exposes no chats directory (#13695)")
            return None
        try:
            from chat_history.file_io import run_in_chat_io_executor

            # The chat I/O pool, not the default executor: #718 moved chat file
            # I/O off the default pool because indexing saturates it, and this
            # await sits inside the leader loop — a stall here delays
            # `update_leadership` against the lease TTL and flaps leadership.
            stat = await run_in_chat_io_executor(os.stat, resolve())
            return stat.st_mtime
        except (OSError, AttributeError) as exc:
            logger.warning("Idle-flush disabled: cannot stat the chats directory (%s) (#13695)", exc)
            return None

    async def _has_idle_pending(self) -> bool:
        """True when an undistilled conversation has been quiet past the threshold (#13695).

        Three gates, cheapest first:

        1. The corpus has been quiet for ``IDLE_FLUSH_S`` — one `os.stat`.
        2. There has been *new activity* since the last idle flush. Without
           this, a conversation the pass cannot get past re-triggers `run_once`
           every leader cycle — 10s instead of hourly, a 360x rise in LLM spend.
        3. Only then, whether anything is actually past the durable cursor —
           reusing the cursor rather than tracking a private notion of
           "unprocessed", so the idle path cannot re-distil what the cron
           already handled.

        Gate 2 keys on the **mtime**, not the cursor. A cursor-based guard was
        inert in exactly the cases that matter: `_read_cursor` returns None for
        a first-ever run and for *any* Redis fault, and during an outage the
        cursor also cannot advance — so the guard disengaged precisely when the
        spin it prevents becomes unbounded. It also released after every
        successful pass (the cursor advances per distilled session), turning
        idle-flush into an unpaced backlog drain that removed the spend bound
        `DISTILLATION_INTERVAL_S` provides.

        Together gates 1 and 2 bound idle flushes to at most one per
        ``IDLE_FLUSH_S``: firing again requires a write, and a write restarts
        the quiet window. No new tuning constant is introduced — the pacing
        falls out of the existing knob.

        Never raises into the leader loop; a failure here simply means the
        interval backstop is what triggers the pass, which is the pre-#13695
        behaviour.
        """
        if IDLE_FLUSH_S <= 0:
            return False
        try:
            mtime = await self._chats_mtime()
            if mtime is None:
                return False
            if max(0.0, time.time() - mtime) < IDLE_FLUSH_S:
                return False
            idle_for = time.time() - mtime
            if self._last_idle_flush_mtime is not None and mtime <= self._last_idle_flush_mtime:
                return False

            # Recorded BEFORE the pending check, not after. The guard means
            # "this activity generation has been evaluated", not "it produced a
            # flush" — recording it only on a flush left it permanently unarmed
            # on a quiet deployment whose cursor is caught up, so gates 1 and 2
            # passed every cycle and gate 3 read and JSON-parsed the entire
            # corpus every 10s forever. Measured: 20 listings in 20 cycles with
            # nothing pending. That is the exact cost this rework claims to have
            # removed, reintroduced one gate later.
            #
            # A transient listing failure therefore consumes the generation and
            # costs one early flush; the interval backstop still sweeps. That is
            # strictly better than polling the whole corpus indefinitely.
            self._last_idle_flush_mtime = mtime

            cursor = await self._read_cursor()
            pending = await self._select_pending_sessions(cursor)
            if not pending:
                return False

            logger.info(
                "Skill distillation idle-flush: %d conversation(s) pending, corpus quiet for %.0fs (#13695)",
                len(pending),
                idle_for,
            )
            return True
        except Exception as exc:
            logger.warning("Idle-flush check failed, falling back to the interval: %s", exc)
            return False

    async def _select_pending_sessions(self, cursor: float | None) -> List[Dict[str, Any]]:
        """Conversations updated after ``cursor``, oldest first, capped per run."""
        manager = await self._get_chat_history_manager()
        if manager is None:
            return []
        sessions = await manager.list_sessions_fast()

        pending = []
        for entry in sessions:
            session_id = entry.get("id") or entry.get("chatId")
            updated_at = _entry_epoch(entry)
            if not session_id:
                continue
            if updated_at is None:
                # Never a *silent* skip: without a usable timestamp the cursor
                # cannot advance past this session, so distilling it would repeat
                # every run forever. Loud and skipped beats silent either way.
                logger.warning("Skill distillation: no usable timestamp for session %s, skipping", session_id)
                continue
            if cursor is not None and updated_at <= cursor:
                continue
            pending.append({"id": session_id, "updated_at": updated_at})

        # Epoch seconds, so ordering is numeric and independent of local time.
        # The previous string sort relied on ISO-8601 sorting lexicographically,
        # which holds only at a fixed UTC offset — at the DST fallback the local
        # clock repeats an hour and sessions in it compared below an already
        # advanced cursor, skipping them permanently (#13948).
        pending.sort(key=lambda item: item["updated_at"])
        return pending[:MAX_SESSIONS_PER_RUN]

    async def _load_history(self, session_id: str) -> List[Dict[str, str]] | None:
        """Load one conversation as ``[{"role": ..., "content": ...}]``.

        ``None`` means **could not read**, which is not the same as *read it and
        there was nothing there* (#14077). Returning ``[]`` for both let the
        caller treat an unreadable conversation as processed and advance the
        cursor past it — the pass reported "2/2 conversations distilled" having
        read neither, and both were dropped permanently on the next run.

        That is exactly what this module's docstring says cannot happen:
        *bounded re-work, never a silently skipped conversation.*
        """
        manager = await self._get_chat_history_manager()
        if manager is None:
            logger.warning("Skill distillation: no chat history manager; cannot read conversation %s", session_id)
            return None

        # `load_session`, NOT `get_session_messages`. #1906 made `load_session`
        # raise PermissionError/ValueError for a denied or corrupted session
        # "instead of silently returning []" — precisely so a caller could tell
        # unreadable from empty. `get_session_messages` then catches both and
        # returns [], discarding the signal for every caller downstream of it.
        #
        # Routing through the wrapper is what made the manager-is-None fix
        # insufficient: the common production case is a session file that exists
        # and cannot be decrypted, and that arrived here as an empty
        # conversation. The exceptions now reach `_distil_session`'s broad
        # handler, which already means *stop the pass*.
        #
        # It is also the more correct read for this caller: the wrapper applies
        # a model-aware retrieval limit, and distillation wants the whole
        # conversation, not a context-window slice of it.
        messages = await manager.load_session(session_id)
        # #14259: read through the shared normaliser. This mapped `role`/`content`
        # directly while the writer stores `sender`/`text`, and it *filtered* on
        # `if msg.get("content")` — so every stored conversation collapsed to [],
        # was reported as distilled, and had the cursor advanced past it. The
        # pipeline had never extracted a skill from a real conversation.
        return as_llm_messages(messages)

    # ------------------------------------------------------------------
    # Cursor
    # ------------------------------------------------------------------

    async def _read_cursor(self) -> float | None:
        """Last distilled conversation timestamp in epoch seconds, or None on a first run.

        Reads a legacy ISO cursor too, so an existing deployment migrates in
        place instead of resetting — a reset re-distils the whole corpus.
        """
        redis = await get_async_redis_client(database=_REDIS_DB)
        if redis is None:
            return None
        try:
            return _cursor_to_epoch(_decode(await redis.get(_CURSOR_KEY)))
        except Exception as exc:
            logger.warning("Skill distillation could not read cursor: %s", exc)
            return None

    async def _write_cursor(self, updated_at: float) -> None:
        """Advance the cursor. Called only after a proposal call has returned."""
        redis = await get_async_redis_client(database=_REDIS_DB)
        if redis is None:
            return
        try:
            await redis.set(_CURSOR_KEY, repr(float(updated_at)))
        except Exception as exc:
            # A cursor that fails to advance costs a re-distillation next run; one that
            # advances without the work having landed costs the conversation entirely.
            logger.warning("Skill distillation could not advance cursor to %s: %s", updated_at, exc)

    # ------------------------------------------------------------------
    # Collaborators (lazy so import stays cheap and tests can inject)
    # ------------------------------------------------------------------

    @staticmethod
    def _list_existing_skills() -> List[Dict[str, str]]:
        """Registered skills as prior art, so extraction can recognise what already exists."""
        try:
            from skills.registry import get_skill_registry

            return [
                {"name": skill.get("name", ""), "description": skill.get("description", "")}
                for skill in get_skill_registry().list_skills()
            ]
        except Exception as exc:
            # Prior art is an accuracy aid, not a precondition — a registry that cannot be
            # read degrades extraction to "propose new only" rather than failing the pass.
            logger.warning("Skill distillation could not list existing skills: %s", exc)
            return []

    def _get_extractor(self) -> SkillExtractor:
        if self._extractor is None:
            self._extractor = SkillExtractor()
        return self._extractor

    def _get_proposer(self) -> SkillProposer:
        if self._proposer is None:
            self._proposer = SkillProposer()
        return self._proposer

    @staticmethod
    async def _get_chat_history_manager():
        """Resolve the shared ChatHistoryManager outside any request scope."""
        try:
            from utils.resource_factory import ResourceFactory

            return await ResourceFactory.get_chat_history_manager()
        except Exception as exc:
            logger.error("Skill distillation could not resolve chat history manager: %s", exc)
            return None


_scheduler: SkillDistillationScheduler | None = None


def get_skill_distillation_scheduler() -> SkillDistillationScheduler:
    """Process-wide scheduler instance."""
    global _scheduler
    if _scheduler is None:
        _scheduler = SkillDistillationScheduler()
    return _scheduler
