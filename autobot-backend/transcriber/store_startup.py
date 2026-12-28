# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Open the transcriber store at backend startup, then propose relocating an old one (#9044, #23454, #23526).

Called by ``initialization/lifespan._init_transcriber_db``. Every step is non-critical: a failure logs a
warning and startup goes on. An old store is only ever PROPOSED for relocation; nothing moves without a
human approval (#17038). An approved relocation only STAGES a verified copy; this is where it takes effect,
before the store is opened, because a swap under an open database would split the brain (#23526).
"""

import asyncio
import fcntl
import os
import time
from pathlib import Path

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

#: How long a shared hold waits for a worker that is mid-swap before giving up, in seconds (#23538).
HOLD_WAIT_SECONDS = float(env("AUTOBOT_TRANSCRIBER_STORE_HOLD_WAIT_SECONDS"))
#: Pause between non-blocking attempts at the shared hold, in seconds.
HOLD_RETRY_SECONDS = float(env("AUTOBOT_TRANSCRIBER_STORE_HOLD_RETRY_SECONDS"))

#: Shortest and longest pause between attempts to open a store that was still being moved at startup, in seconds.
_REOPEN_MIN_PAUSE_SECONDS = 0.1  # a configured wait of 0 must not turn the attempts into a busy loop
_REOPEN_MAX_PAUSE_SECONDS = 5.0

#: The first and the longest pause between attempts to record a copy on its approval, in seconds.
_RECORD_FIRST_PAUSE_SECONDS = 5.0
_RECORD_MAX_PAUSE_SECONDS = 300.0

#: The open descriptor of this process's hold on the store; closing it would release the hold (#23526).
_held_fd: int | None = None


def _open_lock_fd(store: Path) -> None:
    """Open this process's lock file NEXT to the store directory (the swap renames the directory)."""
    global _held_fd
    if _held_fd is None:
        store.parent.mkdir(parents=True, exist_ok=True)
        _held_fd = os.open(store.with_name(store.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)


def _acquire_shared_bounded() -> None:
    """Take the shared hold without ever blocking: retry until ``HOLD_WAIT_SECONDS`` have passed, then time out.

    The first attempt is immediate. Each retry sleeps at most the time left, so a long retry interval cannot
    overshoot the deadline, and expiry is checked before every sleep.
    """
    deadline = time.monotonic() + HOLD_WAIT_SECONDS
    while True:
        try:
            fcntl.flock(_held_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.warning(
                    "Timed out after %.1fs waiting for the transcriber store swap to finish", HOLD_WAIT_SECONDS
                )
                raise TimeoutError(
                    f"transcriber store still locked for a swap after {HOLD_WAIT_SECONDS:g}s; not opening the database"
                ) from None
            time.sleep(min(HOLD_RETRY_SECONDS, remaining))


def claim_store(store: Path) -> bool:
    """Take this process's hold on the store; True only when no other process held it, so a swap is safe.

    The backend runs several workers and restarts a dead one itself, so every worker's lifespan reaches the swap. A
    worker holds the lock for as long as it lives (shared after its swap step). Only one that gets it exclusively,
    with every other worker gone, may swap; a replacement worker cannot, because the survivors hold it, and it
    leaves the staged copy for the next full start. On False the shared hold is already taken, after waiting a
    bounded time for a worker that is mid-swap; a swapper that never lets go raises ``TimeoutError`` (#23538).
    """
    _open_lock_fd(store)
    try:
        fcntl.flock(_held_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        _acquire_shared_bounded()
        return False
    return True


def hold_store_shared(store: Path) -> None:
    """Take this process's shared hold on the store without trying to swap; waits a bounded time for a mid-swap worker.

    A process that opens the database file without ``claim_store`` (the Celery worker) must still be visible to a
    backend that is deciding whether the store is in use, or that backend could rename the directory under it.
    Nothing to hold when an explicit location pins the database outside the data directory. A swapper that never
    lets go raises ``TimeoutError`` after ``HOLD_WAIT_SECONDS`` instead of hanging every caller.
    """
    from transcriber.upload_security import store_location_overridden

    if store_location_overridden():
        return  # the database is not under the data directory, so a swap of it cannot move this file
    _open_lock_fd(store)
    _acquire_shared_bounded()


async def _open_store(app) -> None:
    """Open the one transcriber DB and publish its paths on ``app.state`` for the dependency layer."""
    from transcriber.database import Database
    from transcriber.upload_security import active_store_dir, get_upload_base_dir, transcriber_db_path

    db_path = transcriber_db_path()  # first: it settles which store this process uses (#23764)
    data_dir = active_store_dir()  # the old location until an approved relocation took effect (#23459)
    data_dir.mkdir(parents=True, exist_ok=True)
    upload_dir = get_upload_base_dir()  # the one the path guard allows (#19823)
    (data_dir / "processed").mkdir(exist_ok=True)
    (data_dir / "exports").mkdir(exist_ok=True)
    from transcriber.handover_run import (  # it imports the database, which imports this
        remove_abandoned_parts,
        remove_audio,
    )

    await asyncio.to_thread(remove_abandoned_parts, upload_dir)
    db = Database(str(db_path))  # the one file Celery opens too (#23454)
    await db.connect()
    app.state.transcriber_db = db
    app.state.transcriber_upload_dir = str(upload_dir)
    app.state.transcriber_export_dir = str(data_dir / "exports")
    # Deleted recordings' files an earlier run could not remove; the start does not wait for them (#23906).
    app.state.transcriber_removal_task = asyncio.create_task(remove_audio(db, []), name="transcriber-removals")
    logger.info("Transcriber DB initialized")


#: ``(ok, text, approval id the copy names)`` of what this start did with a staged copy, until it is recorded.
_recopies: list[tuple[bool, str, str | None]] = []


def _refresh_copy(store: Path) -> None:
    """Copy the old store again, noting the outcome for the approval's audit trail (#23459)."""
    from services.transcriber_store_transfer import refresh_staged_store, staged_approval_id
    from transcriber.upload_security import legacy_data_dir

    approval_id = staged_approval_id(store)  # read first: a failed copy removes the marker that names it
    try:
        outcome = refresh_staged_store(legacy_data_dir(), store)  # the old store stayed in use since the copy
    except Exception as exc:
        _recopies.append((False, f"Copying the store again at startup failed: {type(exc).__name__}", approval_id))
        raise
    if outcome is not None:
        text = f"Copied the store again at startup: {outcome.files_copied} files, verified by hash."
        _recopies.append((True, text, approval_id))


def _apply_and_note(store: Path, apply_staged_store) -> bool:
    """Apply the staged copy and note what came of it, for the approval's comment and audit row (#23526)."""
    from services.transcriber_store_transfer import is_staged, staged_approval_id

    staged, approval_id = is_staged(store), staged_approval_id(store)
    try:
        applied = apply_staged_store(store)
    except Exception as exc:
        text = f"Putting the staged store in place at startup failed: {type(exc).__name__}"
        _recopies.append((False, text, approval_id))
        raise
    if applied:
        text = "The staged copy was put in place at startup. The old store is untouched."
        _recopies.append((True, text, approval_id))
    elif staged:
        text = "The staged copy was NOT put in place at startup: the new location was used after it was staged."
        _recopies.append((False, text, approval_id))
    return applied


async def _record_recopies() -> bool:
    """Record what is waiting; False when some of it still is."""
    if not _recopies:
        return True
    try:
        from transcriber.store_relocation_proposal import record_recopy
    except Exception as exc:
        logger.error("Could not record the startup copy on its approval: %s", exc)
        return False
    for entry in list(_recopies):  # every one is tried, so that each is kept on disk
        ok, body, approval_id = entry
        try:
            await record_recopy(ok=ok, body=body, approval_id=approval_id)
            _recopies.remove(entry)  # only once it is on the approval
        except Exception as exc:
            logger.error("Could not record the startup copy on its approval: %s", exc)
    return not _recopies


async def _record_until_done() -> None:
    """Try again, less and less often, until the approval database has taken what a restart would lose."""
    pause = _RECORD_FIRST_PAUSE_SECONDS
    while True:
        await asyncio.sleep(pause)
        if await _record_recopies():
            return
        pause = min(pause * 2, _RECORD_MAX_PAUSE_SECONDS)


def _apply_staged_relocation() -> bool:
    """Put an approved, verified staged copy in place when the destination is still unused (#23526)."""
    from services.transcriber_store_transfer import apply_staged_store
    from transcriber.upload_security import store_location_overridden, transcriber_data_dir

    if store_location_overridden():
        return False  # an explicit location was chosen; no relocation was ever staged for it
    store = transcriber_data_dir()
    if not claim_store(store):
        return False  # another worker has the store open (a replacement worker): the swap waits for a full start
    try:
        _refresh_copy(store)
        return _apply_and_note(store, apply_staged_store)
    finally:
        fcntl.flock(_held_fd, fcntl.LOCK_SH)  # the swap step is over: later workers see the store in use


async def _hold_after_failed_swap() -> bool:
    """After a failed swap step, make sure this process holds the store shared; False means do not open it.

    The database must never be opened without the lifetime shared hold a swapper checks (#23526). A failure that
    left the hold taken is a no-op here; a timeout means a swapper still has the store, so it is opened later.
    """
    from transcriber.upload_security import transcriber_data_dir

    try:
        await asyncio.to_thread(lambda: hold_store_shared(transcriber_data_dir()))
    except Exception as _hold_err:
        logger.error("The transcriber store is not opened yet: no shared hold could be taken: %s", _hold_err)
        return False
    return True


def _shared_hold_now(store: Path) -> bool:
    """One attempt at the shared hold, without waiting."""
    _open_lock_fd(store)
    try:
        fcntl.flock(_held_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


async def _open_once_free(app) -> None:
    """Keep asking for the shared hold and open the store when it is there; requests get a 503 until then.

    A swap copies the whole store, so it can outlast the wait at startup.
    """
    from transcriber.upload_security import transcriber_data_dir

    while True:
        try:
            if await asyncio.to_thread(lambda: _shared_hold_now(transcriber_data_dir())):
                break
        except OSError as exc:
            logger.warning("No shared hold on the transcriber store yet: %s", exc)
        await asyncio.sleep(min(max(HOLD_WAIT_SECONDS, _REOPEN_MIN_PAUSE_SECONDS), _REOPEN_MAX_PAUSE_SECONDS))
    logger.info("The transcriber store is free again; opening it")
    await _open_and_propose(app)


def _open_later(app) -> None:
    """Startup goes on without the store; ``lifespan_shutdown.stop_state_services`` cancels this task."""
    app.state.transcriber_open_task = asyncio.create_task(_open_once_free(app), name="transcriber-store-open")


async def _propose_leftovers(app) -> None:
    """Ask a person about audio files no recording names (#23906); nothing is removed here."""
    try:
        from transcriber.leftover_audio_proposal import propose_leftover_audio  # importing registers the removal

        if getattr(app.state, "transcriber_db", None) is not None:  # no list beside a store that did not open
            await propose_leftover_audio()
    except Exception as exc:
        logger.warning("Leftover audio could not be proposed for removal (non-critical): %s", type(exc).__name__)


async def _open_and_propose(app) -> None:
    try:
        await _open_store(app)
    except Exception as _tc_err:
        logger.warning("Transcriber DB init failed (non-critical): %s", _tc_err)
    await _propose_leftovers(app)
    try:  # once: a module whose import failed must not be run a second time
        import transcriber.store_relocation_proposal as proposer
    except Exception as _load_err:
        logger.warning("The relocation proposer could not be loaded (non-critical): %s", _load_err)
        return
    try:
        await proposer.recover_run_record()
    except Exception as _record_err:
        logger.warning("The relocation record could not be checked (non-critical): %s", _record_err)
    try:
        await proposer.propose_store_relocation()
    except Exception as _reloc_err:
        logger.warning("Transcriber store relocation proposal failed (non-critical): %s", _reloc_err)


async def init_transcriber_store(app) -> None:
    """Apply a staged relocation, open the store, then propose one if an old store is left behind (#23526)."""
    if not env("TRANSCRIBER_ENABLED"):  # the one place the setting is read
        logger.info("Transcriber store not opened: TRANSCRIBER_ENABLED is off")
        return
    may_open = True
    try:
        await asyncio.to_thread(_apply_staged_relocation)
    except TimeoutError as _busy_err:
        logger.error("The transcriber store is not opened yet: a swapper still holds it: %s", _busy_err)
        may_open = False
    except Exception as _swap_err:
        logger.error("Applying the staged transcriber store failed; the store opens as it is: %s", _swap_err)
        may_open = await _hold_after_failed_swap()
    if not await _record_recopies():  # ``lifespan_shutdown.stop_state_services`` cancels this task
        app.state.transcriber_recopy_task = asyncio.create_task(_record_until_done(), name="transcriber-recopy-record")
    if may_open:
        await _open_and_propose(app)
    else:
        _open_later(app)
