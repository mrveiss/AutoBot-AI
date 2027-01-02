// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * useEventBus — unified event composable (#6488)
 *
 * Single entry point for channel-based real-time events: `useLiveEvents` (subscriptions and
 * connection, over LiveEventService) plus the resync listener.  The migration target for the WebSocket managers:
 * useGlobalWebSocket's callers moved here (#9062) and it was retired (#15402).
 *
 * Today's scope (Phase 1):
 *   - Screens use this composable; useLiveEvents is its event half
 *   - useWebSocket stays for connections to one specific endpoint
 *   - Full consolidation deferred to Phase 2 (#6488 follow-up) once the
 *     backend bus facade (#6486) is in place and endpoint unification is done
 *
 * Usage:
 *   const { subscribe, isConnected, connectionState } = useEventBus()
 *   const unsub = subscribe('agent:abc', (event) => { ... })
 *   // Channels: 'global', 'agent:{id}', 'task:{id}', 'workflow:{id}'
 */

import { onUnmounted, getCurrentInstance, type ComputedRef } from 'vue'
import { useLiveEvents } from '@/composables/useLiveEvents'
import liveEventService, {
  type LiveEvent,
  type LiveEventCallback,
  type LiveEventResyncCallback,
} from '@/services/LiveEventService'
import type { ConnectionState } from '@/services/GlobalWebSocketService'

export type EventBusCallback = LiveEventCallback

export interface UseEventBusReturn {
  isConnected: ComputedRef<boolean>
  connectionState: ComputedRef<ConnectionState>
  /**
   * Subscribe to a channel.  Returns an unsubscribe function.
   * Auto-cleans up on component unmount.
   * `onResync` runs when the server says events may be missing: read the state again.
   */
  subscribe: (channel: string, callback: EventBusCallback, onResync?: LiveEventResyncCallback) => () => void
  unsubscribe: (channel: string, callback: EventBusCallback) => void
  connect: (token?: string) => Promise<void>
  disconnect: () => void
}

export function useEventBus(): UseEventBusReturn {
  const events = useLiveEvents()
  const resyncStops: Array<() => void> = []

  const subscribe = (
    channel: string,
    callback: EventBusCallback,
    onResync?: LiveEventResyncCallback,
  ): (() => void) => {
    const stopEvents = events.subscribe(channel, callback)
    if (!onResync) return stopEvents
    const stopResync = liveEventService.onResync(channel, onResync)
    resyncStops.push(stopResync)
    return () => {
      stopEvents()
      stopResync()
    }
  }

  // Outside a component useLiveEvents says so, once, and nothing is removed automatically.
  if (getCurrentInstance()) onUnmounted(() => resyncStops.forEach((stop) => stop()))

  return { ...events, subscribe }
}

export default useEventBus
export type { LiveEvent, ConnectionState }
