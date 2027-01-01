// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * useEventBus — unified event composable (#6488)
 *
 * Single entry point for channel-based real-time events.  Wraps the existing
 * LiveEventService, which already handles channel-scoped subscriptions and
 * WebSocket lifecycle.  The migration target for the WebSocket managers:
 * useGlobalWebSocket's callers moved here (#9062) and it was retired (#15402).
 *
 * Today's scope (Phase 1):
 *   - One composable replaces useLiveEvents for new code
 *   - useWebSocket stays for connections to one specific endpoint
 *   - Full consolidation deferred to Phase 2 (#6488 follow-up) once the
 *     backend bus facade (#6486) is in place and endpoint unification is done
 *
 * Usage:
 *   const { subscribe, isConnected, connectionState } = useEventBus()
 *   const unsub = subscribe('agent:abc', (event) => { ... })
 *   // Channels: 'global', 'agent:{id}', 'task:{id}', 'workflow:{id}'
 */

import { computed, onUnmounted, getCurrentInstance, type ComputedRef } from 'vue'
import { createLogger } from '@/utils/debugUtils'
import liveEventService, {
  type LiveEvent,
  type LiveEventCallback,
  type LiveEventResyncCallback,
} from '@/services/LiveEventService'
import type { ConnectionState } from '@/services/GlobalWebSocketService'

const logger = createLogger('useEventBus')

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
  const unsubscribers: Array<() => void> = []

  const isConnected = computed(() => liveEventService.isConnected.value)
  const connectionState = computed(() => liveEventService.connectionState.value)

  const subscribe = (
    channel: string,
    callback: EventBusCallback,
    onResync?: LiveEventResyncCallback,
  ): (() => void) => {
    const stopEvents = liveEventService.subscribe(channel, callback)
    const stopResync = onResync ? liveEventService.onResync(channel, onResync) : undefined
    const unsub = (): void => {
      stopEvents()
      stopResync?.()
    }
    unsubscribers.push(unsub)
    return unsub
  }

  const unsubscribe = (channel: string, callback: EventBusCallback): void => {
    liveEventService.unsubscribe(channel, callback)
  }

  const connect = (token?: string): Promise<void> => liveEventService.connect(token)
  const disconnect = (): void => liveEventService.disconnect()

  const instance = getCurrentInstance()
  if (instance) {
    onUnmounted(() => {
      unsubscribers.forEach((unsub) => unsub())
    })
  } else {
    logger.warn('useEventBus: Not inside Vue component, manual cleanup required')
  }

  return { isConnected, connectionState, subscribe, unsubscribe, connect, disconnect }
}

export default useEventBus
export type { LiveEvent, ConnectionState }
