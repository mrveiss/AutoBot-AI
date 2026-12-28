# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Vault writes wait out a root-key rotation (#23198) and a new value stays pending until promoted (#23201).

Real ``services/slm_vault.py`` and envelope over in-memory rows (``tests/test_slm_vault_double.py``).
"""

import asyncio
import base64
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from test_slm_vault_double import ROOT_KEY_ENV, install, mark_rotation_unmoved  # noqa: E402

_TYPE = "system-secret"
KEY, FIRST, SECOND = "hf_token", "first-value-0123", "second-value-4567"  # pragma: allowlist secret


@pytest.fixture()
def vault(monkeypatch):
    return install(monkeypatch)


def _run(coro):
    return asyncio.run(coro)


def _new_root() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


def _rotating(vault):
    """A vault holding KEY whose rewrap pass has run; returns the new root key (not yet loaded)."""
    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE, actor="admin-1"))
    new_root = _new_root()
    assert _run(vault.rotation.rewrap_secret(None, KEY, new_root, actor="admin-2")) is True
    return new_root


def test_a_write_during_a_rotation_is_refused_and_leaves_the_entry_as_it_was(vault):
    _rotating(vault)
    sealed = dict(vault.rows[KEY].sealed_value)
    with pytest.raises(vault.module.SlmVaultRotationInProgress):
        _run(vault.module.set_secret(None, KEY, SECOND, secret_type=_TYPE, actor="admin-1"))
    with pytest.raises(vault.module.SlmVaultRotationInProgress):
        _run(vault.module.set_secret(None, "fresh", SECOND, secret_type=_TYPE, actor="admin-1"))
    with pytest.raises(vault.module.SlmVaultRotationInProgress):
        _run(vault.module.delete_secret(None, KEY, actor="admin-1"))
    assert vault.rows[KEY].sealed_value == sealed and "fresh" not in vault.rows


def test_the_refusal_maps_to_503_with_a_detail_that_names_the_rotation(vault):
    _rotating(vault)
    try:
        _run(vault.module.set_secret(None, KEY, SECOND, secret_type=_TYPE, actor="admin-1"))
    except vault.module.SlmVaultError as exc:
        refused = vault.module.refusal_http(exc)
    assert refused.status_code == 503 and "rotation is in progress" in refused.detail


def test_a_write_after_the_cutover_succeeds_and_the_entry_opens_under_the_new_key(vault, monkeypatch):
    new_root = _rotating(vault)
    monkeypatch.setenv(ROOT_KEY_ENV, new_root)  # the cutover: the process now runs with the new root key
    _run(vault.module.set_secret(None, KEY, SECOND, secret_type=_TYPE, actor="admin-1"))
    assert _run(vault.module.get_secret(None, KEY)) == SECOND
    assert vault.module.ROTATION_MARKER in vault.rows  # only finish_rotation removes it (#23198)


def test_a_worker_still_on_the_old_key_stays_refused_after_the_cutover(vault, monkeypatch):
    """A rolling restart: the marker stays, so an old-key worker cannot seal under the old KEK."""
    old_root = os.environ[ROOT_KEY_ENV]
    new_root = _rotating(vault)
    monkeypatch.setenv(ROOT_KEY_ENV, new_root)
    _run(vault.module.set_secret(None, KEY, SECOND, secret_type=_TYPE, actor="admin-1"))  # a restarted worker
    monkeypatch.setenv(ROOT_KEY_ENV, old_root)  # a worker not yet restarted
    with pytest.raises(vault.module.SlmVaultRotationInProgress):
        _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE, actor="admin-1"))


def test_a_rewrap_to_another_key_is_refused_while_a_rotation_is_marked_and_a_retry_of_the_same_one_is_not(vault):
    first_root = _rotating(vault)
    marker = dict(vault.rows[vault.module.ROTATION_MARKER].sealed_value)

    with pytest.raises(vault.module.SlmVaultBadRotationKey):
        _run(vault.rotation.rewrap_secret(None, KEY, _new_root(), actor="admin-2"))

    assert vault.rows[vault.module.ROTATION_MARKER].sealed_value == marker  # the first rotation is unchanged
    assert _run(vault.rotation.rewrap_secret(None, KEY, first_root, actor="admin-2")) is True  # same target: a retry


def test_finish_removes_the_marker_audits_it_and_needs_the_marked_key(vault):
    new_root = _rotating(vault)
    os.environ[ROOT_KEY_ENV] = new_root  # this process has cut over (the fixture's monkeypatch restores it)
    with pytest.raises(vault.module.SlmVaultBadRotationKey):
        _run(vault.rotation.finish_rotation(None, _new_root(), actor="admin-3"))
    assert vault.module.ROTATION_MARKER in vault.rows
    assert _run(vault.rotation.finish_rotation(None, new_root, actor="admin-3")) is True
    assert _run(vault.rotation.finish_rotation(None, new_root, actor="admin-3")) is False
    assert vault.audit[-1]["operation"] == "rotation-finish" and new_root not in repr(vault.audit)
    assert vault.module.ROTATION_MARKER not in vault.rows


def test_abort_is_refused_while_an_entry_is_sealed_under_the_new_key_and_lists_it(vault):
    new_root = _rotating(vault)
    with pytest.raises(vault.module.SlmVaultRotationNotAbortable) as refused:
        _run(vault.rotation.abort_rotation(None, new_root, actor="admin-3"))
    assert refused.value.names == [KEY] and KEY in str(refused.value)
    assert vault.module.ROTATION_MARKER in vault.rows  # the block stays


def test_abort_lifts_a_rotation_marked_before_any_entry_moved_and_audits_it(vault):
    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE, actor="admin-1"))
    new_root = _new_root()
    _run(mark_rotation_unmoved(vault, new_root))
    assert _run(vault.rotation.abort_rotation(None, new_root, actor="admin-3")) is True
    assert _run(vault.rotation.abort_rotation(None, new_root, actor="admin-3")) is False
    _run(vault.module.set_secret(None, KEY, SECOND, secret_type=_TYPE, actor="admin-1"))
    assert [e["operation"] for e in vault.audit][-2:] == ["rotation-abort", "rotate"]


def test_abort_stays_refused_after_a_rewrapped_entry_was_deleted(vault, monkeypatch):
    """The scan finds nothing under the new key once the moved row is gone; the marker's own record still refuses."""
    new_root = _rotating(vault)
    assert vault.rows[vault.module.ROTATION_MARKER].sealed_value[vault.rotation.MOVED_KEY] is True
    monkeypatch.setenv(ROOT_KEY_ENV, new_root)  # a worker on the new key deletes the only entry
    assert _run(vault.module.delete_secret(None, KEY, actor="admin-1")) is True
    with pytest.raises(vault.module.SlmVaultRotationNotAbortable) as refused:
        _run(vault.rotation.abort_rotation(None, new_root, actor="admin-3"))
    assert refused.value.names == [] and vault.module.ROTATION_MARKER in vault.rows


def test_a_same_target_retry_after_finish_leaves_no_marker_so_another_rotation_is_not_refused(vault, monkeypatch):
    new_root = _rotating(vault)
    monkeypatch.setenv(ROOT_KEY_ENV, new_root)
    assert _run(vault.rotation.finish_rotation(None, new_root, actor="admin-3")) is True
    assert _run(vault.rotation.rewrap_secret(None, KEY, new_root, actor="admin-2")) is True  # nothing to move
    assert vault.module.ROTATION_MARKER not in vault.rows
    assert _run(vault.rotation.rewrap_secret(None, KEY, _new_root(), actor="admin-2")) is True  # a later rotation


def test_finish_lists_an_entry_whose_dek_moved_but_whose_value_does_not_open(vault, monkeypatch):
    new_root = _rotating(vault)
    monkeypatch.setenv(ROOT_KEY_ENV, new_root)
    vault.rows[KEY].sealed_value = {}  # a malformed payload: the DEK check alone would pass it
    with pytest.raises(vault.module.SlmVaultRotationNotFinishable) as refused:
        _run(vault.rotation.finish_rotation(None, new_root, actor="admin-3"))
    assert refused.value.names == [KEY] and vault.module.ROTATION_MARKER in vault.rows


def test_abort_refuses_a_key_the_marker_does_not_name(vault):
    new_root = _new_root()
    _run(mark_rotation_unmoved(vault, new_root))
    with pytest.raises(vault.module.SlmVaultError):
        _run(vault.rotation.abort_rotation(None, _new_root(), actor="admin-3"))
    assert vault.module.ROTATION_MARKER in vault.rows


def test_the_marker_name_is_reserved_for_every_entry_api_and_maps_to_422(vault):
    marker = vault.module.ROTATION_MARKER
    calls = (
        lambda: vault.module.set_secret(None, marker, SECOND, secret_type=_TYPE),
        lambda: vault.module.delete_secret(None, marker),
        lambda: vault.module.get_entry(None, marker),
        lambda: vault.module.update_metadata(None, marker, category="x", description=None),
    )
    for call in calls:
        with pytest.raises(vault.module.SlmVaultReservedName) as refused:
            _run(call())
    http = vault.module.refusal_http(refused.value)
    assert http.status_code == 422 and http.detail == vault.module.RESERVED_NAME_DETAIL


def test_a_pending_value_leaves_the_active_one_served_until_promoted(vault):
    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE, actor="admin-1"))
    assert _run(vault.module.set_pending(None, KEY, SECOND, secret_type=_TYPE, actor="admin-1")) == "pending"
    assert _run(vault.module.get_secret(None, KEY)) == FIRST
    _run(vault.module.promote_pending(None, KEY, actor="admin-1"))
    assert _run(vault.module.get_secret(None, KEY)) == SECOND
    assert vault.names() == [KEY]
    assert vault.audit[-1]["operation"] == "promote"
    assert FIRST not in repr(vault.audit) and SECOND not in repr(vault.audit)


def test_promoting_with_nothing_pending_is_a_no_op_so_a_retry_is_safe(vault):
    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE, actor="admin-1"))
    assert _run(vault.module.promote_pending(None, KEY, actor="admin-1")) is None
    assert _run(vault.module.get_secret(None, KEY)) == FIRST


def test_a_first_value_promotes_into_a_new_entry(vault):
    _run(vault.module.set_pending(None, KEY, FIRST, secret_type=_TYPE, actor="admin-1"))
    assert _run(vault.module.get_secret(None, KEY)) is None
    assert _run(vault.module.promote_pending(None, KEY, actor="admin-1")) is not None
    assert _run(vault.module.get_secret(None, KEY)) == FIRST


def test_a_promotion_during_a_rotation_is_refused(vault):
    _rotating(vault)
    with pytest.raises(vault.module.SlmVaultRotationInProgress):
        _run(vault.module.promote_pending(None, KEY, actor="admin-1"))


class _RotationLock:
    """The advisory lock's semantics for one event loop: shared holders exclude an exclusive taker, until their commit."""

    def __init__(self) -> None:
        self.shared: set = set()
        self.exclusive = None
        self.changed = asyncio.Condition()

    async def take(self, *, exclusive: bool) -> None:
        task = asyncio.current_task()
        async with self.changed:
            if exclusive:
                await self.changed.wait_for(lambda: not (self.shared - {task}) and self.exclusive in (None, task))
                self.exclusive = task
            else:
                await self.changed.wait_for(lambda: self.exclusive in (None, task))
                self.shared.add(task)

    async def release(self) -> None:
        task = asyncio.current_task()
        async with self.changed:
            self.shared.discard(task)
            self.exclusive = None if self.exclusive is task else self.exclusive
            self.changed.notify_all()


def _model_the_locks(vault, monkeypatch) -> _RotationLock:
    """Replace the recorded lock with real exclusion that is released when the vault's scope (the commit) ends."""
    from contextlib import asynccontextmanager

    lock, scoped = _RotationLock(), vault.module._scoped

    async def take(_session, *, exclusive):
        await lock.take(exclusive=exclusive)

    @asynccontextmanager
    async def committing(db):
        try:
            async with scoped(db) as session:
                yield session
        finally:
            await lock.release()

    monkeypatch.setattr(vault.rotation, "_lock_rotation", take)
    monkeypatch.setattr(vault.module, "_scoped", committing)
    return lock


async def _spin_until(condition, tasks, seconds: float = 5.0) -> None:
    """Yield to the loop until *condition*; a task that ended first (raising its error) or the deadline fails."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while not condition():
        for task in tasks:
            if task.done():
                task.result()  # re-raises the task's own failure
                raise AssertionError("a task ended before the condition held")
        if loop.time() > deadline:
            raise AssertionError("the condition did not hold before the deadline")
        await asyncio.sleep(0)


def test_a_writer_that_read_no_marker_commits_before_the_marker_can_and_is_rewrapped(vault, monkeypatch):
    """The interleaving of #23198's race: write reads "no marker", rewrap tries to mark, write commits, then marks."""
    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE, actor="admin-1"))
    _model_the_locks(vault, monkeypatch)
    new_root = _new_root()
    gate, events = asyncio.Event(), []
    audit = vault.module._audit

    async def paused_audit(*args, **kwargs):
        if args[1] == vault.module.OP_REWRAP:  # the rewrap's own audit passes through: only the writer pauses
            return await audit(*args, **kwargs)
        events.append("writer read no marker")
        await gate.wait()  # the writer is between its marker read and its commit
        return await audit(*args, **kwargs)

    monkeypatch.setattr(vault.module, "_audit", paused_audit)

    async def scenario():
        writer = asyncio.create_task(vault.module.set_secret(None, KEY, SECOND, secret_type=_TYPE, actor="admin-1"))
        tasks = [writer]
        try:
            await _spin_until(lambda: bool(events), tasks)  # an early-exiting writer fails here, not in a hang
            tasks.append(asyncio.create_task(vault.rotation.rewrap_secret(None, KEY, new_root, actor="admin-2")))
            for _ in range(20):
                await asyncio.sleep(0)
            events.append(f"marker present while writer open: {vault.module.ROTATION_MARKER in vault.rows}")
            gate.set()
            await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

    _run(scenario())

    assert events == ["writer read no marker", "marker present while writer open: False"]
    assert vault.module.ROTATION_MARKER in vault.rows
    monkeypatch.setenv(ROOT_KEY_ENV, new_root)  # the cutover: the write that raced the marker still opens
    assert _run(vault.module.get_secret(None, KEY)) == SECOND


def test_a_writer_and_the_rewrap_take_the_lock_in_the_modes_the_race_needs(vault):
    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE, actor="admin-1"))
    _run(vault.rotation.rewrap_secret(None, KEY, _new_root(), actor="admin-2"))
    assert vault.locks == [("rotation", False), ("rotation", True)]  # shared for the write, exclusive for the rewrap


def test_a_promotion_refuses_a_value_another_request_staged_over_its_own(vault):
    """#23201: request A promotes only what A staged; B's later value stays pending, never activated for A."""
    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE, actor="admin-1"))
    a_token, b_token = vault.module.staged_token("p1-value-0123"), vault.module.staged_token("p2-value-4567")
    _run(vault.module.set_pending(None, KEY, "p1-value-0123", secret_type=_TYPE))
    _run(vault.module.set_pending(None, KEY, "p2-value-4567", secret_type=_TYPE))  # B replaces A's pending value

    with pytest.raises(vault.module.SlmVaultStagedSuperseded):
        _run(vault.module.promote_pending(None, KEY, staged=a_token))

    assert _run(vault.module.get_secret(None, KEY)) == FIRST  # P2 was not activated on A's behalf
    assert _run(vault.module.promote_pending(None, KEY, staged=b_token)) == vault.rows[KEY].secret_id
    assert _run(vault.module.get_secret(None, KEY)) == "p2-value-4567"


def test_a_late_promotion_finding_nothing_pending_is_refused_when_a_rival_promoted_first(vault):
    """A stages, B stages, B promotes, A promotes: A must not report success for B's value (#23201)."""
    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE, actor="admin-1"))
    a_token, b_token = vault.module.staged_token("p1-value-0123"), vault.module.staged_token("p2-value-4567")
    _run(vault.module.set_pending(None, KEY, "p1-value-0123", secret_type=_TYPE))
    _run(vault.module.set_pending(None, KEY, "p2-value-4567", secret_type=_TYPE))
    _run(vault.module.promote_pending(None, KEY, staged=b_token))

    with pytest.raises(vault.module.SlmVaultStagedSuperseded):
        _run(vault.module.promote_pending(None, KEY, staged=a_token))

    assert _run(vault.module.promote_pending(None, KEY, staged=b_token)) is None  # B's own retry stays idempotent


def test_a_staged_value_is_never_an_entry_a_caller_can_address(vault):
    """A caller-chosen name with the staging suffix could be overwritten by a stage or deleted by a promotion."""
    staged = vault.module.pending_name(KEY)
    calls = (
        lambda: vault.module.set_secret(None, staged, SECOND, secret_type=_TYPE),
        lambda: vault.module.delete_secret(None, staged),
        lambda: vault.module.get_secret(None, staged),
        lambda: vault.module.get_entry(None, staged),
        lambda: vault.module.update_metadata(None, staged, category="x", description=None),
    )
    for call in calls:
        with pytest.raises(vault.module.SlmVaultReservedName):
            _run(call())
    assert _run(vault.module.set_pending(None, KEY, SECOND, secret_type=_TYPE)) == "pending"  # staging still works
    assert staged in vault.rows and _run(vault.module.list_secrets(None)) == []  # but it is not listed


def test_dropping_a_staged_value_leaves_the_active_one_and_is_audited(vault):
    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE, actor="admin-1"))
    _run(vault.module.set_pending(None, KEY, SECOND, secret_type=_TYPE, actor="admin-1"))
    assert _run(vault.module.delete_pending(None, KEY, actor="admin-1")) is True
    assert _run(vault.module.delete_pending(None, KEY, actor="admin-1")) is False  # nothing staged now
    assert vault.names() == [KEY] and _run(vault.module.get_secret(None, KEY)) == FIRST
    assert vault.audit[-1]["operation"] == "delete" and vault.audit[-1]["resource"] == vault.module.pending_name(KEY)


def test_save_stage_drop_and_promote_each_take_the_per_name_lock(vault):
    steps = (
        lambda: vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE, actor="admin-1"),
        lambda: vault.module.set_pending(None, KEY, SECOND, secret_type=_TYPE, actor="admin-1"),
        lambda: vault.module.delete_pending(None, KEY, actor="admin-1"),
        lambda: vault.module.set_pending(None, KEY, SECOND, secret_type=_TYPE, actor="admin-1"),
        lambda: vault.module.promote_pending(None, KEY, actor="admin-1"),
    )
    for step in steps:
        vault.name_locks.clear()
        _run(step())
        assert vault.name_locks == [KEY]


def test_the_marker_name_is_as_long_as_a_name_can_be_and_is_refused_as_an_entry_name(vault):
    assert len(vault.module.ROTATION_MARKER) == vault.module.NAME_MAX_LENGTH
    with pytest.raises(vault.module.SlmVaultReservedName):
        vault.module.refuse_reserved_vault_name(vault.module.ROTATION_MARKER)


def test_a_guard_check_before_an_external_delete_refuses_while_a_rotation_is_in_progress(vault):
    _rotating(vault)
    with pytest.raises(vault.module.SlmVaultRotationInProgress):
        _run(vault.module.ensure_writable(None))
