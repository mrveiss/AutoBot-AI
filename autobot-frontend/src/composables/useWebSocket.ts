// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * useWebSocket Composable
 *
 * Generic WebSocket management for individual connections to specific endpoints.
 * Handles connection lifecycle, reconnection, and cleanup.
 *
 * NOTE: This is for individual WebSocket connections (e.g., /api/logs/stream, /api/terminal).
 * For channel-based real-time events, use useEventBus instead.
 */

import { backoffDelay } from '@autobot/ui'
import { ref, computed, onScopeDispose, getCurrentScope, watch, unref, toValue, toRaw, type Ref, type MaybeRefOrGetter } from 'vue'
import { createLogger } from '@/utils/debugUtils'
import { redactUrlForLogging, redactErrorForLogging } from '@/utils/redactUrlForLogging'
import { onCompanySwitch, withCompanyScope } from '@/utils/companyScopedSocket'

// Create scoped logger for useWebSocket
const logger = createLogger('useWebSocket')

/** Tells a close of the live socket from a close of a replaced one. */
export interface WebSocketCloseInfo {
  /** True when the closed socket is the one the composable currently holds. */
  current: boolean
}

export interface UseWebSocketOptions {
  /**
   * Auto-connect on mount
   * @default true
   */
  autoConnect?: boolean

  /**
   * Auto-reconnect on close/error
   * @default true
   */
  autoReconnect?: boolean

  /**
   * Asked when a retry is due to be scheduled and again before it opens a socket; false ends the
   * retries (#24512). For a refusal code of one endpoint, or a sign-in that has since gone.
   */
  shouldReconnect?: (event: CloseEvent) => boolean

  /**
   * How long a socket must stay open before the attempt count starts again, in ms (0 = as soon as it opens).
   * Without it a connection that opens and is dropped each time retries for ever (#24512).
   * @default 0
   */
  attemptsResetAfter?: number

  /**
   * Maximum reconnection attempts (0 = infinite)
   * @default 5
   */
  maxReconnectAttempts?: number

  /**
   * Base reconnection delay in ms
   * @default 1000
   */
  reconnectDelay?: number

  /**
   * Maximum reconnection delay in ms (for exponential backoff)
   * @default 10000
   */
  maxReconnectDelay?: number

  /**
   * Connection timeout in ms
   * @default 5000
   */
  connectionTimeout?: number

  /**
   * Heartbeat/ping interval in ms (0 = disabled)
   * @default 0
   */
  heartbeatInterval?: number

  /**
   * Heartbeat/ping message
   * @default 'ping'
   */
  heartbeatMessage?: string

  /**
   * Parse incoming messages as JSON
   * @default false
   */
  parseJSON?: boolean

  /**
   * WebSocket subprotocols to offer on the handshake (#16457) -- e.g. the
   * `['bearer', '<jwt>']` pair from `buildAuthenticatedWsSubprotocols()`, so
   * an auth token travels via `Sec-WebSocket-Protocol` instead of the URL.
   * Accepts a reactive ref or a getter (re-read on every `connect()`, since a
   * token can change between calls -- #17009's callers pass
   * `() => buildAuthenticatedWsSubprotocols() ?? undefined`) or a plain array.
   * `undefined` (no token yet) or omitted entirely -> `new
   * WebSocket(url)`, the unauthenticated single-argument form, unchanged for
   * every existing caller that does not pass it.
   * @default undefined
   */
  protocols?: MaybeRefOrGetter<string[] | undefined>

  /**
   * Name the selected company in the URL (`company_id`) and reopen on a company switch (#21997), for a socket
   * that reaches a chat session. Off by default: a terminal or dashboard socket is not company-scoped.
   * @default false
   */
  companyScoped?: boolean

  /**
   * Callback when connection opens
   */
  onOpen?: (event: Event) => void

  /**
   * Callback when message received
   */
  onMessage?: (data: unknown) => void

  /**
   * Callback when error occurs
   */
  onError?: (event: Event) => void

  /**
   * Callback when connection closes. Also called for a socket that disconnect() or a newer
   * connect() already replaced; `info.current` is false for that stale close, so a caller that
   * keeps its own connection state must ignore it (#21548).
   */
  onClose?: (event: CloseEvent, info: WebSocketCloseInfo) => void
}

/** Delay before reconnect() and the URL watcher reopen a socket they just closed. */
export const URL_RESTART_DELAY_MS = 100

// `protocols` stays optional: Required<> would strip the `undefined` its type
// deliberately allows (#17009), and an absent value means "offer none".
const DEFAULT_OPTIONS: Required<Omit<UseWebSocketOptions, 'protocols'>> = {
  autoConnect: true,
  companyScoped: false,
  autoReconnect: true,
  shouldReconnect: () => true,
  attemptsResetAfter: 0,
  maxReconnectAttempts: 5,
  reconnectDelay: 1000,
  maxReconnectDelay: 10000, // Issue #821: Cap at 10s for better UX (was 30s)
  connectionTimeout: 5000,
  heartbeatInterval: 0,
  heartbeatMessage: 'ping',
  parseJSON: false,
  onOpen: () => {},
  onMessage: () => {},
  onError: () => {},
  onClose: () => {}
}

/**
 * Create a managed WebSocket connection
 *
 * @param url - WebSocket URL (reactive or static)
 * @param options - Configuration options
 *
 * @example
 * ```typescript
 * const { isConnected, lastMessage, send, connect, disconnect } = useWebSocket(
 *   'ws://localhost:8001/api/logs/stream',
 *   {
 *     autoReconnect: true,
 *     onMessage: (data) => console.log('Received:', data)
 *   }
 * )
 * ```
 */
export function useWebSocket(
  url: Ref<string> | string,
  options: UseWebSocketOptions = {}
) {
  const opts = { ...DEFAULT_OPTIONS, ...options }

  // Reactive state
  const ws = ref<WebSocket | null>(null)
  const isConnected = ref(false)
  const isConnecting = ref(false)
  const lastMessage = ref<unknown>(null)
  const errors = ref<Error[]>([])
  const error = computed<Error | null>(() => {
    if (errors.value.length === 0) return null
    if (errors.value.length === 1) return errors.value[0]
    return new Error(errors.value.map((e) => e.message).join('; '))
  })
  const reconnectAttempts = ref(0)

  // Timers
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null
  let heartbeatTimer: ReturnType<typeof setInterval> | null = null
  let connectionTimeoutTimer: ReturnType<typeof setTimeout> | null = null
  let stableTimer: ReturnType<typeof setTimeout> | null = null
  // The 100 ms restart of reconnect() and of the URL watcher. Kept apart from clearTimers():
  // disconnect() detaches the old socket from `ws` but its onclose handler stays attached and
  // calls clearTimers() when the close event arrives, which would cancel a pending restart.
  let restartTimer: ReturnType<typeof setTimeout> | null = null
  // Set once the owning scope is disposed. Not set by disconnect(): a manual
  // disconnect() followed by connect() must keep working.
  let disposed = false
  // URL the newest socket was created with. The URL watcher restarts only for a URL that differs
  // from it: a caller that assigns the URL ref and then calls connect() has already opened the
  // socket to the new URL, and restarting it would drop that socket for an identical one (#21564).
  let socketUrl: string | null = null

  const clearRestartTimer = () => {
    if (restartTimer) {
      clearTimeout(restartTimer)
      restartTimer = null
    }
  }

  /** Reconnect shortly after the current socket was closed (reconnect() and the URL watcher). */
  const scheduleRestart = () => {
    clearRestartTimer()
    restartTimer = setTimeout(() => {
      restartTimer = null
      connect()
    }, URL_RESTART_DELAY_MS)
  }

  /**
   * Clear all timers
   */
  const clearTimers = () => {
    if (stableTimer) {
      clearTimeout(stableTimer)
      stableTimer = null
    }
    if (reconnectTimer) {
      clearTimeout(reconnectTimer)
      reconnectTimer = null
    }
    if (heartbeatTimer) {
      clearInterval(heartbeatTimer)
      heartbeatTimer = null
    }
    if (connectionTimeoutTimer) {
      clearTimeout(connectionTimeoutTimer)
      connectionTimeoutTimer = null
    }
  }

  /**
   * Start heartbeat/ping
   */
  const startHeartbeat = () => {
    if (opts.heartbeatInterval > 0 && ws.value && ws.value.readyState === WebSocket.OPEN) {
      heartbeatTimer = setInterval(() => {
        if (ws.value && ws.value.readyState === WebSocket.OPEN) {
          ws.value.send(opts.heartbeatMessage)
        }
      }, opts.heartbeatInterval)
    }
  }

  /** True while `socket` is the one `ws` holds; `ws` is a deep ref, so compare the raw object. */
  const isCurrentSocket = (socket: WebSocket) => toRaw(ws.value) === socket

  /** Back off and reconnect after the current socket closed, or report that the attempts ran out. */
  const reconnectAfterClose = (event: CloseEvent) => {
    if (
      opts.autoReconnect &&
      !disposed &&
      event.code !== 1000 && // Normal closure
      event.code !== 1008 && // Policy violation: the server refused this client, and a retry cannot change that
      opts.shouldReconnect(event) &&
      (opts.maxReconnectAttempts === 0 || reconnectAttempts.value < opts.maxReconnectAttempts)
    ) {
      // Exponential backoff: delay * 2^attempts
      const delay = backoffDelay(reconnectAttempts.value, {
        base: opts.reconnectDelay,
        max: opts.maxReconnectDelay,
      })

      logger.info(`Reconnecting in ${delay}ms (attempt ${reconnectAttempts.value + 1})`)

      reconnectTimer = setTimeout(() => {
        if (!opts.shouldReconnect(event)) return // e.g. signed out while the delay ran
        reconnectAttempts.value++
        connect()
      }, delay)
    } else if (opts.maxReconnectAttempts > 0 && reconnectAttempts.value >= opts.maxReconnectAttempts) {
      logger.warn('Max reconnection attempts reached')
      errors.value = [...errors.value, new Error('Max reconnection attempts reached')]
    }
  }

  /**
   * Connect to WebSocket
   */
  const connect = () => {
    if (disposed) {
      return // The owner is gone: nothing may open a socket nobody will close
    }
    if (isConnecting.value || (ws.value && ws.value.readyState === WebSocket.OPEN)) {
      return // Already connecting or connected
    }

    const wsUrl = unref(url)
    if (!wsUrl) {
      logger.error('Invalid URL:', redactUrlForLogging(wsUrl))
      return
    }

    isConnecting.value = true
    errors.value = []
    socketUrl = wsUrl

    try {
      // #16457: an auth token travels as a subprotocol, never in the URL.
      const subprotocols = toValue(opts.protocols)
      const openUrl = opts.companyScoped ? withCompanyScope(wsUrl) : wsUrl
      const socket = subprotocols ? new WebSocket(openUrl, subprotocols) : new WebSocket(openUrl)
      ws.value = socket

      // Connection timeout
      if (opts.connectionTimeout > 0) {
        connectionTimeoutTimer = setTimeout(() => {
          if (isConnecting.value) {
            // Per-attempt timeout is debug; the close handler schedules backoff
            // and surfaces a single "max attempts" message if it never connects.
            logger.debug('WebSocket connection timeout')
            errors.value = [...errors.value, new Error('Connection timeout')]
            ws.value?.close()
          }
        }, opts.connectionTimeout)
      }

      socket.onopen = (event) => {
        isConnected.value = true
        isConnecting.value = false
        errors.value = []
        clearTimers()
        if (opts.attemptsResetAfter <= 0) reconnectAttempts.value = 0
        else stableTimer = setTimeout(() => (reconnectAttempts.value = 0), opts.attemptsResetAfter)

        logger.info('Connected to:', redactUrlForLogging(wsUrl))

        // Start heartbeat
        startHeartbeat()

        // Callback
        opts.onOpen(event)
      }

      socket.onmessage = (event) => {
        try {
          const data = opts.parseJSON ? JSON.parse(event.data) : event.data
          lastMessage.value = data
          opts.onMessage(data)
        } catch (err) {
          logger.error('Error parsing message:', err)
          lastMessage.value = event.data
          opts.onMessage(event.data)
        }
      }

      socket.onerror = (event) => {
        if (!isCurrentSocket(socket)) return // Detached by disconnect(): its error is nobody's (#21530)
        // BUG3: a raw WebSocket `Event` has no message — don't log it as an
        // Error object. The reconnect/close handler drives user-facing state.
        logger.debug('WebSocket error:', event instanceof Event ? event.type : String(event))
        errors.value = [...errors.value, new Error('WebSocket error')]
        isConnecting.value = false
        // Clear heartbeat timer - dead socket should not keep sending pings (#820)
        if (heartbeatTimer) {
          clearInterval(heartbeatTimer)
          heartbeatTimer = null
        }
        opts.onError(event)
      }

      socket.onclose = (event) => {
        // disconnect() detaches a socket from `ws` but leaves its handlers attached, so this can be a
        // close that arrives after the socket was replaced. The flags and timers below belong to the
        // CURRENT socket; a stale close must not touch them (#21530).
        const current = isCurrentSocket(socket)
        if (current) {
          isConnected.value = false
          isConnecting.value = false
          clearTimers()
        }

        logger.info('Closed:', { code: event.code, reason: event.reason })
        // Still delivered for a detached socket: callers use it to learn that their own disconnect() took effect.
        opts.onClose(event, { current })

        if (current) reconnectAfterClose(event)
      }
    } catch (err) {
      // #14989: no upstream scheme validation here (the terminal plugin checks only for an empty URL),
      // so a misconfigured base URL reaches new WebSocket() and throws a
      // SyntaxError whose .message embeds the full attempted URL -- token
      // included -- verbatim, in every major browser.
      logger.error('Connection error:', redactErrorForLogging(err))
      errors.value = [...errors.value, err instanceof Error ? err : new Error('Connection error')]
      isConnecting.value = false
    }
  }

  /**
   * Disconnect from WebSocket
   */
  const disconnect = (code: number = 1000, reason: string = 'Client disconnect') => {
    clearTimers()
    clearRestartTimer()

    if (ws.value) {
      // Disable auto-reconnect for manual disconnect
      const wasAutoReconnect = opts.autoReconnect
      opts.autoReconnect = false

      ws.value.close(code, reason)
      ws.value = null

      // Restore auto-reconnect setting
      opts.autoReconnect = wasAutoReconnect
    }

    isConnected.value = false
    isConnecting.value = false
    reconnectAttempts.value = 0 // the next connect() is a fresh one, not a further retry of this socket
  }

  /**
   * Send data through WebSocket
   */
  const send = (data: unknown): boolean => {
    if (!ws.value || ws.value.readyState !== WebSocket.OPEN) {
      logger.warn('Cannot send - not connected')
      return false
    }

    try {
      const payload = typeof data === 'string' ? data : JSON.stringify(data)
      ws.value.send(payload)
      return true
    } catch (err) {
      logger.error('Error sending data:', err)
      errors.value = [...errors.value, err instanceof Error ? err : new Error('Send error')]
      return false
    }
  }

  /**
   * Manually trigger reconnection
   */
  const reconnect = () => {
    disconnect()
    reconnectAttempts.value = 0
    scheduleRestart()
  }

  // Watch URL changes and reconnect
  if (url && typeof url !== 'string') {
    watch(url, (newUrl, oldUrl) => {
      if (newUrl !== oldUrl && newUrl !== socketUrl && (isConnected.value || isConnecting.value)) {
        logger.info('URL changed, disconnecting old connection before reconnecting...')
        // Disconnect old connection first to prevent accumulating connections (#820)
        disconnect()
        reconnectAttempts.value = 0
        scheduleRestart()
      }
    })
  }

  // A company switch reopens a live socket so its URL carries the new company (#21997)
  if (opts.companyScoped) onCompanySwitch(() => (isConnected.value || isConnecting.value) && reconnect())

  // Auto-connect on mount
  if (opts.autoConnect) {
    connect()
  }

  // Cleanup when effect scope disposes (component unmount or scope.stop())
  if (getCurrentScope()) {
    onScopeDispose(() => {
      disposed = true
      disconnect()
    })
  }

  return {
    // State
    ws,
    isConnected,
    isConnecting,
    lastMessage,
    error,
    reconnectAttempts,

    // Methods
    connect,
    disconnect,
    send,
    reconnect
  }
}
