// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * useKnowledgeChanges (#23560): run `onChange` when knowledge this user may read has changed.
 *
 * The `knowledge_changed` event says only what changed; the view reads it again through its normal,
 * access-checked routes. The same happens when events may have been lost: a `resync`, or a reconnect.
 * Calls never overlap and start at least `KNOWLEDGE_MIN_READ_INTERVAL_MS` apart; a hidden tab only
 * remembers that something changed and reads once when it is visible again.
 */

import { onUnmounted, watch } from 'vue'
import { useEventBus } from '@/composables/useEventBus'
import liveEventService from '@/services/LiveEventService'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useKnowledgeChanges')

export const KNOWLEDGE_CHANGES_CHANNEL = 'knowledge:changes'
export const KNOWLEDGE_CHANGED_EVENT = 'knowledge_changed'
export const KNOWLEDGE_READ_DELAY_MS = 500
export const KNOWLEDGE_MIN_READ_INTERVAL_MS = 10_000

import type { LinkChange } from '@/composables/knowledge/useKnowledgeGraphEntities'

interface KnowledgeChange {
  kind: string
  id: string
  change: string
}

/** The facts an event names as there to be read: those it changed, and both ends of a changed relation. */
function _namedFacts(payload: unknown): string[] {
  const changes = (payload as { changes?: KnowledgeChange[] } | undefined)?.changes ?? []
  return changes.flatMap(({ kind, id, change }) => {
    if (kind === 'fact') return change === 'removed' ? [] : [id]
    const parts = id.split('|')
    return kind === 'relation' && parts.length === 3 ? [parts[0], parts[2]] : []
  })
}

function _linkChanges(payload: unknown): LinkChange[] {
  const changes = (payload as { changes?: KnowledgeChange[] } | undefined)?.changes ?? []
  return changes.flatMap(({ kind, id, change }) => (kind === 'relation' ? [{ id, removed: change === 'removed' }] : []))
}

export function useKnowledgeChanges(
  onChange: (namedFacts: string[], linkChanges: LinkChange[]) => Promise<void>,
): void {
  const { subscribe, connect, isConnected } = useEventBus()
  const named = new Set<string>()
  const links = new Map<string, boolean>() // relation name -> removed; the latest event wins
  let timer: ReturnType<typeof setTimeout> | null = null
  let lastStart = Number.NEGATIVE_INFINITY
  let reading = false
  let waiting = false // something changed that no read has started for
  let stopped = false
  let wasConnected = isConnected.value

  async function read(): Promise<void> {
    timer = null
    if (document.hidden) return // the visibility listener schedules it
    waiting = false
    reading = true
    lastStart = Date.now()
    const facts = [...named]
    named.clear()
    const linkChanges = [...links].map(([id, removed]) => ({ id, removed }))
    links.clear()
    try {
      await onChange(facts, linkChanges)
    } catch (error) {
      logger.warn('Reading a knowledge change failed', error)
    } finally {
      reading = false
    }
    if (waiting) schedule()
  }

  function schedule(): void {
    waiting = true
    if (stopped || reading || document.hidden) return
    const wait = Math.max(KNOWLEDGE_READ_DELAY_MS, lastStart + KNOWLEDGE_MIN_READ_INTERVAL_MS - Date.now())
    timer ??= setTimeout(read, wait)
  }

  // As useBackoffPoller does: nothing is read for a tab nobody looks at.
  const onVisibilityChange = (): void => {
    if (document.hidden) {
      if (timer) clearTimeout(timer)
      timer = null
    } else if (waiting) {
      schedule()
    }
  }
  document.addEventListener('visibilitychange', onVisibilityChange)

  subscribe(KNOWLEDGE_CHANGES_CHANNEL, (event) => {
    if (event.event_type !== KNOWLEDGE_CHANGED_EVENT) return
    _namedFacts(event.payload).forEach((id) => named.add(id))
    _linkChanges(event.payload).forEach(({ id, removed }) => links.set(id, removed))
    schedule()
  })
  const stopResync = liveEventService.onResync(KNOWLEDGE_CHANGES_CHANNEL, schedule)
  // The event is not replayed, so what happened while the socket was down is read on reconnect.
  watch(isConnected, (connected) => {
    if (connected && wasConnected) schedule()
    wasConnected ||= connected
  })
  onUnmounted(() => {
    stopped = true
    stopResync()
    document.removeEventListener('visibilitychange', onVisibilityChange)
    if (timer) clearTimeout(timer)
  })
  connect().catch((error: unknown) => logger.debug('Live events not connected yet', error))
}
