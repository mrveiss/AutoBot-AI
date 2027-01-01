// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #21946: the approved-delete watch reacts to the completion event only: done / refused / failed, expiry, ignored events.
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'

type Listener = (event: { event_type: string; payload?: Record<string, unknown> }) => void

const { unsubscribe, subscribe, offResync, onResync } = vi.hoisted(() => ({
  unsubscribe: vi.fn(),
  subscribe: vi.fn(),
  offResync: vi.fn(),
  onResync: vi.fn(),
}))
let listener: Listener | null = null
let resyncListener: (() => void) | null = null

vi.mock('@/services/LiveEventService', () => ({ default: { subscribe, onResync } }))

import { WATCH_TTL_MS, watchApprovedDelete } from '../approvedDeleteWatch'

function emit(eventType: string, approvalId: string, extra: Record<string, unknown> = {}) {
  listener?.({ event_type: eventType, payload: { approval_id: approvalId, ...extra } })
}

describe('watchApprovedDelete (#21946)', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    unsubscribe.mockReset()
    subscribe.mockReset()
    subscribe.mockImplementation((_channel: string, cb: Listener) => {
      listener = cb
      return unsubscribe
    })
    offResync.mockReset()
    onResync.mockReset()
    onResync.mockImplementation((_channel: string, cb: () => void) => {
      resyncListener = cb
      return offResync
    })
  })

  afterEach(() => {
    // Expire any watch a test left behind so module state does not leak between tests.
    vi.advanceTimersByTime(WATCH_TTL_MS + 1)
    vi.useRealTimers()
    listener = null
  })

  it('subscribes once to the global channel for any number of watches', () => {
    watchApprovedDelete('a1', vi.fn(), vi.fn())
    watchApprovedDelete('a2', vi.fn(), vi.fn())
    expect(subscribe).toHaveBeenCalledTimes(1)
    expect(subscribe.mock.calls[0][0]).toBe('global')
  })

  it('approval_approved alone changes nothing: the action has not finished', () => {
    const onDone = vi.fn()
    const onNotDone = vi.fn()
    watchApprovedDelete('a1', onDone, onNotDone)
    emit('approval_approved', 'a1')
    expect(onDone).not.toHaveBeenCalled()
    expect(onNotDone).not.toHaveBeenCalled()
    expect(unsubscribe).not.toHaveBeenCalled()
  })

  it('approval_approved at the edge of the TTL re-arms the deadline so the completion still arrives', () => {
    const onDone = vi.fn()
    const onNotDone = vi.fn()
    watchApprovedDelete('a1', onDone, onNotDone)
    vi.advanceTimersByTime(WATCH_TTL_MS - 1000)
    emit('approval_approved', 'a1')
    vi.advanceTimersByTime(2000) // past the ORIGINAL deadline
    expect(onNotDone).not.toHaveBeenCalled()
    emit('approval_action_completed', 'a1', { outcome: 'done', reason: null })
    expect(onDone).toHaveBeenCalledTimes(1)
    expect(onNotDone).not.toHaveBeenCalled()
  })

  it('a done completion runs onDone once, with no re-read, and ends the watch', async () => {
    const onDone = vi.fn()
    const onNotDone = vi.fn()
    watchApprovedDelete('a1', onDone, onNotDone)
    emit('approval_approved', 'a1')
    emit('approval_action_completed', 'a1', { outcome: 'done', reason: null })
    expect(onDone).toHaveBeenCalledTimes(1)
    expect(onNotDone).not.toHaveBeenCalled()
    expect(unsubscribe).toHaveBeenCalledTimes(1)
    emit('approval_action_completed', 'a1', { outcome: 'done', reason: null })
    expect(onDone).toHaveBeenCalledTimes(1)
  })

  it.each(['refused', 'failed'])('a %s completion runs onNotDone and never onDone', (outcome) => {
    const onDone = vi.fn()
    const onNotDone = vi.fn()
    watchApprovedDelete('a1', onDone, onNotDone)
    emit('approval_action_completed', 'a1', { outcome, reason: 'handler_error' })
    expect(onNotDone).toHaveBeenCalledTimes(1)
    expect(onDone).not.toHaveBeenCalled()
  })

  it.each([
    'approval_rejected',
    'approval_withdrawn',
    'approval_expired',
    'approval_revision_requested',
  ])('%s drops the watch and touches nothing', (eventType) => {
    const onDone = vi.fn()
    const onNotDone = vi.fn()
    watchApprovedDelete('a1', onDone, onNotDone)
    emit(eventType, 'a1')
    expect(onDone).not.toHaveBeenCalled()
    expect(onNotDone).not.toHaveBeenCalled()
    expect(unsubscribe).toHaveBeenCalledTimes(1)
  })

  it('ignores completions for other approvals and events without an approval id', () => {
    const onDone = vi.fn()
    watchApprovedDelete('a1', onDone, vi.fn())
    emit('approval_action_completed', 'other', { outcome: 'done' })
    listener?.({ event_type: 'approval_action_completed', payload: { outcome: 'done' } })
    expect(onDone).not.toHaveBeenCalled()
    expect(unsubscribe).not.toHaveBeenCalled()
  })

  it('an entry expires after WATCH_TTL_MS and a later completion does nothing', () => {
    const onDone = vi.fn()
    const onNotDone = vi.fn()
    watchApprovedDelete('a1', onDone, onNotDone)
    vi.advanceTimersByTime(WATCH_TTL_MS - 1)
    expect(unsubscribe).not.toHaveBeenCalled()
    expect(onNotDone).not.toHaveBeenCalled()
    vi.advanceTimersByTime(1)
    expect(unsubscribe).toHaveBeenCalledTimes(1)
    // A missed completion event is not replayed: expiry resyncs exactly once, then forgets.
    expect(onNotDone).toHaveBeenCalledTimes(1)
    vi.advanceTimersByTime(WATCH_TTL_MS * 2)
    emit('approval_action_completed', 'a1', { outcome: 'done' })
    expect(onDone).not.toHaveBeenCalled()
    expect(onNotDone).toHaveBeenCalledTimes(1)
  })

  it('on resync asks every waiting watch to read its list again and stays armed', () => {
    const onDone = vi.fn()
    const first = vi.fn()
    const second = vi.fn()
    watchApprovedDelete('a1', onDone, first)
    watchApprovedDelete('a2', vi.fn(), second)
    expect(onResync).toHaveBeenCalledTimes(1)
    expect(onResync.mock.calls[0][0]).toBe('global')
    resyncListener!()
    expect(first).toHaveBeenCalledTimes(1)
    expect(second).toHaveBeenCalledTimes(1)
    emit('approval_action_completed', 'a1', { outcome: 'done' })
    expect(onDone).toHaveBeenCalledTimes(1)
    expect(offResync).not.toHaveBeenCalled()
    emit('approval_action_completed', 'a2', { outcome: 'done' })
    expect(offResync).toHaveBeenCalledTimes(1)
  })

  it('watching the same approval again replaces the earlier watch', () => {
    const first = vi.fn()
    const second = vi.fn()
    watchApprovedDelete('a1', first, vi.fn())
    watchApprovedDelete('a1', second, vi.fn())
    emit('approval_action_completed', 'a1', { outcome: 'done' })
    expect(first).not.toHaveBeenCalled()
    expect(second).toHaveBeenCalledTimes(1)
  })
})
