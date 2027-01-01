// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Keeps a list honest after a proposed deletion is approved (#21886, #21946).
 *
 * The server publishes `approval_action_completed` on the `global` live-event channel once the approved action has
 * run (`approval_execution.py`, `run_post_approval_actions`). Its payload is `{ approval_id, outcome, reason }` with
 * `outcome` one of `done | refused | failed` and `reason` a fixed code. This watcher waits for that event and
 * nothing else: `done` runs `onDone` (the rows really are gone), `refused` / `failed` run `onNotDone` (the rows
 * still exist, so the list is re-read). `approval_approved` never completes a watch -- it is published BEFORE the
 * action runs and says nothing about whether it finished -- but it re-arms the watch's deadline, so an approval at
 * the edge of the TTL still waits a full TTL for the action to complete. A rejected, withdrawn or expired approval
 * drops the watch without touching the list. A watch also expires after `WATCH_TTL_MS`, so no entry outlives a
 * page that never receives the event (navigation, a missed WebSocket). The completion event is not replayed on a
 * reconnect (`PersistStrategy.BOTH`), so expiry runs `onNotDone` ONCE -- a single bounded re-read, never a retry
 * loop -- before the watch is forgotten. When the server says events may be missing, each waiting watch runs
 * `onNotDone` to have its list read again and stays armed: the completion may still come.
 */
import liveEventService, { type LiveEvent } from '@/services/LiveEventService'

const GLOBAL_CHANNEL = 'global'
const COMPLETION_EVENT = 'approval_action_completed'
const APPROVED_EVENT = 'approval_approved'
const DECIDED_EVENTS = new Set([
  'approval_rejected',
  'approval_revision_requested',
  'approval_withdrawn',
  'approval_expired',
])
/** How long a watch waits for its approved action to complete before it is forgotten. */
export const WATCH_TTL_MS = 15 * 60 * 1000

interface Watch {
  onDone: () => void
  onNotDone: () => void
  expiry: ReturnType<typeof setTimeout>
}

function arm(approvalId: string): ReturnType<typeof setTimeout> {
  return setTimeout(() => forget(approvalId)?.onNotDone(), WATCH_TTL_MS)
}

const waiting = new Map<string, Watch>()
let unsubscribe: (() => void) | null = null

function forget(approvalId: string): Watch | undefined {
  const watch = waiting.get(approvalId)
  if (!watch) return undefined
  clearTimeout(watch.expiry)
  waiting.delete(approvalId)
  if (waiting.size === 0) {
    unsubscribe?.()
    unsubscribe = null
  }
  return watch
}

function onEvent(event: LiveEvent): void {
  const id = event.payload?.approval_id
  if (typeof id !== 'string') return
  if (event.event_type === COMPLETION_EVENT) {
    const watch = forget(id)
    if (!watch) return
    if (event.payload?.outcome === 'done') watch.onDone()
    else watch.onNotDone()
  } else if (event.event_type === APPROVED_EVENT) {
    const watch = waiting.get(id)
    if (!watch) return
    clearTimeout(watch.expiry)
    watch.expiry = arm(id)
  } else if (DECIDED_EVENTS.has(event.event_type)) {
    forget(id)
  }
}

function onResync(): void {
  waiting.forEach((watch) => watch.onNotDone())
}

function listen(): () => void {
  const offEvents = liveEventService.subscribe(GLOBAL_CHANNEL, onEvent)
  const offResync = liveEventService.onResync(GLOBAL_CHANNEL, onResync)
  return () => {
    offEvents()
    offResync()
  }
}

/** Run `onDone` when approval `approvalId`'s action completed, `onNotDone` when it was refused or failed. */
export function watchApprovedDelete(approvalId: string, onDone: () => void, onNotDone: () => void): void {
  forget(approvalId)
  waiting.set(approvalId, { onDone, onNotDone, expiry: arm(approvalId) })
  if (!unsubscribe) unsubscribe = listen()
}
