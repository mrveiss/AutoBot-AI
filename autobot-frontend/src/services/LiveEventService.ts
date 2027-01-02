// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Live Event Service - Scoped Real-Time Events (#1408)
 *
 * Channel-aware WebSocket client for entity-scoped event streaming.
 * Supports channels: agent:{id}, task:{id}, workflow:{id}, global
 *
 * AutoBot - AI-Powered Automation Platform
 * Author: mrveiss
 */

import { backoffDelay } from '@autobot/ui'
import { ref, watch, type Ref } from 'vue'
import { createLogger } from '@/utils/debugUtils'
import { fetchWithAuth } from '@/utils/fetchWithAuth'
import config, { getApiBase } from '@/config/ssot-config'
import { buildAuthenticatedWsSubprotocols } from '@/utils/buildAuthenticatedWsUrl'
import { onCompanySwitch, withCompanyScope } from '@/utils/companyScopedSocket'
import { useUserStore } from '@/stores/useUserStore'
import { whenPiniaReady } from '@/utils/whenPiniaReady'
import type { ConnectionState } from '@/services/GlobalWebSocketService'

// (#6488) Canonical type lives in GlobalWebSocketService; re-export under the
// old name so existing callers that import LiveEventConnectionState continue to
// compile without changes.
export type { ConnectionState }
export type LiveEventConnectionState = ConnectionState
export type LiveEventCallback = (event: LiveEvent) => void

/** Parsed live event received from the server */
export interface LiveEvent {
  type: 'live_event'
  channel: string
  event_type: string
  /** Absent when the server delivered the event without knowing its number. */
  event_id?: number
  payload: Record<string, unknown>
}

/** Approval decision sent to the backend agent loop (#4092) */
export interface ApprovalDecision {
  approval_id: string
  approved: boolean
  comment?: string
  task_id?: string
}

/** Steering message sent to a running agent task (#10543) */
export interface SteeringMessage {
  task_id: string
  guidance: string
}

/** Server could not produce a complete history for a channel (#14818). */
export interface LiveEventResync {
  type: 'resync'
  channel: string
  reason: string
}

/** Callback invoked when a channel's local view must be rebuilt from scratch. */
export type LiveEventResyncCallback = (resync: LiveEventResync) => void

type ServerMessage =
  | LiveEvent
  | LiveEventResync
  | { type: 'connection_established'; message: string }
  | { type: 'subscribed'; channel: string; replayed?: number }
  | { type: 'unsubscribed'; channel: string }
  | { type: 'pong' }
  | { type: 'ping' }
  | { type: 'error'; message: string }

const logger = createLogger('LiveEventService')

class LiveEventService {
  private ws: WebSocket | null = null
  private reconnectAttempts = 0
  private readonly maxReconnectAttempts = 5
  private readonly baseDelay = 1000
  private readonly maxDelay = 16000
  private heartbeatInterval: ReturnType<typeof setInterval> | null = null
  private readonly heartbeatTimeout = 30000

  private readonly subscribedChannels = new Set<string>()
  private readonly channelListeners = new Map<string, Set<LiveEventCallback>>()

  // #14818: highest event_id seen per channel. Sent back as last_event_id on
  // re-subscribe so the server can replay what was missed while disconnected.
  // Without this the disconnect window was a silent hole — events vanished with
  // no error anywhere.
  private readonly lastEventIds = new Map<string, number>()
  private readonly resyncListeners = new Map<string, Set<LiveEventResyncCallback>>()

  readonly isConnected: Ref<boolean> = ref(false)
  readonly connectionState: Ref<LiveEventConnectionState> = ref('disconnected')

  // #14822: the `/live` suffix now lives in `config.liveEventsUrl` rather than
  // being appended here. The old comment warned that `config.websocketUrl`
  // already ends in `/api/ws`, so prepending `/ws/` would build
  // `wss://host/api/ws/ws/live` and 404 — the named getter removes the chance
  // of getting that wrong at each call site.
  //
  // #16457: token via the Sec-WebSocket-Protocol subprotocol, not the URL --
  // it no longer lands in server access logs or browser history. An explicit
  // token (e.g. test override) takes precedence over the shared helper.
  // Returns null when no token is available so connect() can defer instead of
  // producing a guaranteed-403 handshake.
  private getSubprotocols(token?: string): string[] | null {
    if (token) return ['bearer', token]
    return buildAuthenticatedWsSubprotocols()
  }

  async connect(token?: string): Promise<void> {
    if (
      this.ws &&
      (this.ws.readyState === WebSocket.CONNECTING ||
        this.ws.readyState === WebSocket.OPEN)
    ) {
      return
    }
    const url = config.liveEventsUrl
    const subprotocols = this.getSubprotocols(token)
    if (subprotocols === null) {
      // #6692: no token yet — defer until login (auto-connect watcher retries)
      logger.debug('LiveEventService: no token, deferring connect until login')
      this.connectionState.value = 'disconnected'
      return
    }
    this.connectionState.value = 'connecting'
    this._cleanup()
    logger.debug('Connecting LiveEventService', { attempt: this.reconnectAttempts + 1 })
    return new Promise<void>((resolve, reject) => {
      try {
        this.ws = new WebSocket(withCompanyScope(url), subprotocols)
      } catch (err: unknown) {
        this._handleError(err)
        reject(err)
        return
      }
      const socket = this.ws
      const timeout = setTimeout(() => {
        if (this.ws !== socket) return // #23167: a newer attempt owns the service; this deadline is not its
        this._handleError(new Error('Connection timeout'))
        socket?.close()
        reject(new Error('Connection timeout'))
      }, 5000)
      this.ws.onopen = () => {
        clearTimeout(timeout)
        this._onOpen(resolve)
      }
      this.ws.onmessage = (ev: MessageEvent) => this._onMessage(ev)
      this.ws.onerror = (ev: Event) => {
        clearTimeout(timeout)
        this._handleError(ev)
        reject(ev)
      }
      this.ws.onclose = (ev: CloseEvent) => {
        clearTimeout(timeout)
        this._onClose(ev)
      }
    })
  }

  private _onOpen(resolve: () => void): void {
    logger.debug('LiveEventService connected')
    this.connectionState.value = 'connected'
    this.isConnected.value = true
    this.reconnectAttempts = 0
    this._startHeartbeat()
    for (const channel of this.subscribedChannels) {
      this._sendAction('subscribe', channel)
    }
    resolve()
  }

  private _onMessage(event: MessageEvent): void {
    let msg: ServerMessage
    try {
      msg = JSON.parse(event.data as string) as ServerMessage
    } catch {
      logger.error('Failed to parse live event message')
      return
    }
    if (msg.type === 'ping') {
      this._send({ action: 'ping' })
      return
    }
    if (msg.type === 'pong') return
    if (msg.type === 'resync') {
      this._handleResync(msg)
      return
    }
    if (msg.type === 'subscribed') {
      // `replayed` tells us how much history the server rebuilt for us. Worth a
      // log line: a non-zero value is the reconnect path actually working.
      logger.debug('Subscribed', { channel: msg.channel, replayed: msg.replayed ?? 0 })
      return
    }
    if (
      msg.type === 'error' ||
      msg.type === 'connection_established' ||
      msg.type === 'unsubscribed'
    ) {
      logger.debug('Server ack:', msg.type)
      return
    }
    if (msg.type === 'live_event') {
      this._dispatchLiveEvent(msg as LiveEvent)
    }
  }

  /**
   * Handle a server resync directive (#14818).
   *
   * The server could not give us a complete history, so the local view for this
   * channel is untrustworthy. Drop the marker — resubscribing from a stale one
   * would ask for a replay the server has already said it cannot produce — and
   * tell listeners to rebuild.
   */
  private _handleResync(msg: LiveEventResync): void {
    logger.warn('Resync required for channel', { channel: msg.channel, reason: msg.reason })
    this.lastEventIds.delete(msg.channel)
    const listeners = this.resyncListeners.get(msg.channel)
    if (listeners) {
      listeners.forEach((cb) => {
        try {
          cb(msg)
        } catch (err: unknown) {
          logger.error('Error in resync listener:', err)
        }
      })
    }
  }

  /**
   * Register a callback invoked when `channel` needs a full rebuild (#14818).
   * Returns an unregister function.
   */
  onResync(channel: string, callback: LiveEventResyncCallback): () => void {
    let listeners = this.resyncListeners.get(channel)
    if (!listeners) {
      listeners = new Set()
      this.resyncListeners.set(channel, listeners)
    }
    listeners.add(callback)
    return () => {
      const current = this.resyncListeners.get(channel)
      if (!current) return
      current.delete(callback)
      if (current.size === 0) this.resyncListeners.delete(channel)
    }
  }

  /** Highest event_id seen on `channel`, or undefined if none yet (#14818). */
  lastSeenEventId(channel: string): number | undefined {
    return this.lastEventIds.get(channel)
  }

  private _dispatchLiveEvent(event: LiveEvent): void {
    // #14818: advance the marker before dispatch. Guard against going backwards
    // — a replayed batch must never lower the high-water mark.
    const previous = this.lastEventIds.get(event.channel)
    if (event.event_id !== undefined && (previous === undefined || event.event_id > previous)) {
      this.lastEventIds.set(event.channel, event.event_id)
    }

    const listeners = this.channelListeners.get(event.channel)
    if (listeners) {
      listeners.forEach((cb) => {
        try {
          cb(event)
        } catch (err: unknown) {
          logger.error('Error in live event listener:', err)
        }
      })
    }
  }

  private _onClose(event: CloseEvent): void {
    logger.debug('LiveEventService closed', { code: event.code, reason: event.reason })
    this.connectionState.value = 'disconnected'
    this.isConnected.value = false
    this._stopHeartbeat()
    this._scheduleReconnect(event)
  }

  private _handleError(error: unknown): void {
    this.connectionState.value = 'error'
    // BUG2: a raw WebSocket `Event` has no `.message`, so logging it printed
    // "LiveEventService error: Event". Extract a meaningful string instead, and
    // keep per-attempt failures at debug level — the give-up is logged once in
    // _scheduleReconnect so reconnect cycles don't flood the console.
    const message = error instanceof Error
      ? error.message
      : error instanceof Event
        ? (error.type || 'connection error')
        : String(error)
    logger.debug('LiveEventService connection error:', message)
  }

  private _scheduleReconnect(event: CloseEvent): void {
    if (event.code === 1000 || event.code === 4001) return
    if (this.reconnectAttempts >= this.maxReconnectAttempts) {
      // BUG2: log ONCE on final give-up; connectionState ('error') is the single
      // source of truth the UI reads to show degraded realtime status.
      this.connectionState.value = 'error'
      logger.warn(
        `LiveEventService: giving up after ${this.maxReconnectAttempts} attempts — realtime events disabled`
      )
      return
    }
    this.reconnectAttempts++
    const delay = backoffDelay(this.reconnectAttempts - 1, {
      base: this.baseDelay,
      max: this.maxDelay,
      jitterMs: 1000,
    })
    logger.debug(
      `LiveEventService: reconnecting in ${Math.round(delay)}ms (${this.reconnectAttempts}/${this.maxReconnectAttempts})`
    )
    setTimeout(() => {
      if (this.connectionState.value !== 'connected') {
        this.connect().catch((err: unknown) =>
          // Per-attempt reconnect failures are debug noise; the final give-up
          // is logged once above when maxReconnectAttempts is reached.
          logger.debug('LiveEventService reconnect attempt failed:',
            err instanceof Error ? err.message : err instanceof Event ? err.type : String(err))
        )
      }
    }, delay)
  }

  /**
   * Subscribe to a channel and register a callback.
   * Returns an unsubscribe function.
   */
  subscribe(channel: string, callback: LiveEventCallback): () => void {
    if (!this.channelListeners.has(channel)) {
      this.channelListeners.set(channel, new Set())
    }
    this.channelListeners.get(channel)!.add(callback)
    const isNew = !this.subscribedChannels.has(channel)
    this.subscribedChannels.add(channel)
    if (isNew && this.isConnected.value) {
      this._sendAction('subscribe', channel)
    }
    return () => this.unsubscribe(channel, callback)
  }

  unsubscribe(channel: string, callback: LiveEventCallback): void {
    const listeners = this.channelListeners.get(channel)
    if (!listeners) return
    listeners.delete(callback)
    if (listeners.size === 0) {
      this.channelListeners.delete(channel)
      this.subscribedChannels.delete(channel)
      if (this.isConnected.value) {
        this._sendAction('unsubscribe', channel)
      }
    }
  }

  /**
   * Send an approval decision to the agent loop (#4092).
   *
   * The backend polls for APPROVAL_RESPONSE events on the event stream;
   * this method publishes the decision via the existing WebSocket connection
   * using an "approval_response" action so the server can relay it into Redis.
   *
   * Returns true if the message was sent, false if the socket was unavailable.
   */
  sendApprovalDecision(decision: ApprovalDecision): boolean {
    const sent = this._send({
      action: 'approval_response',
      approval_id: decision.approval_id,
      approved: decision.approved,
      comment: decision.comment ?? null,
      task_id: decision.task_id ?? null,
    })
    if (sent) {
      logger.debug('Sent approval decision', {
        approval_id: decision.approval_id,
        approved: decision.approved,
      })
    } else {
      logger.error('Failed to send approval decision — WebSocket not open')
    }
    return sent
  }

  /**
   * Send a steering message to a running agent task (#10543).
   *
   * Posts to POST /api/agent-terminal/tasks/{task_id}/steer via fetch so the
   * backend queues it in the loop's steering inbox.  The guidance is absorbed
   * at the next ANALYZE_EVENTS phase without restarting the loop.
   *
   * Returns the parsed response on success or throws on HTTP error.
   */
  async sendSteeringMessage(msg: SteeringMessage): Promise<Record<string, unknown>> {
    const url = `${getApiBase()}/agent-terminal/tasks/${encodeURIComponent(msg.task_id)}/steer`
    const resp = await fetchWithAuth(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ guidance: msg.guidance, task_id: msg.task_id }),
      credentials: 'include',
    })
    if (!resp.ok) {
      const text = await resp.text()
      logger.error('sendSteeringMessage failed:', resp.status, text)
      throw new Error(`Steering request failed (${resp.status}): ${text}`)
    }
    const data = (await resp.json()) as Record<string, unknown>
    logger.debug('Steering message sent', {
      task_id: msg.task_id,
      steering_id: data['steering_id'],
    })
    return data
  }

  disconnect(): void {
    this.reconnectAttempts = this.maxReconnectAttempts
    this._cleanup()
    this.connectionState.value = 'disconnected'
    this.isConnected.value = false
  }

  private _sendAction(action: 'subscribe' | 'unsubscribe', channel: string): void {
    if (action === 'subscribe') {
      // #14818: only send a marker we actually hold. Omitting it (rather than
      // sending 0) keeps a first-ever subscribe distinguishable from a resume.
      const lastEventId = this.lastEventIds.get(channel)
      this._send(
        lastEventId === undefined
          ? { action, channel }
          : { action, channel, last_event_id: lastEventId }
      )
      return
    }
    this._send({ action, channel })
  }

  private _send(data: Record<string, unknown>): boolean {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      try {
        this.ws.send(JSON.stringify(data))
        return true
      } catch (err: unknown) {
        logger.error('LiveEventService send error:', err)
      }
    }
    return false
  }

  private _startHeartbeat(): void {
    this._stopHeartbeat()
    this.heartbeatInterval = setInterval(() => {
      if (this.ws && this.ws.readyState === WebSocket.OPEN) {
        this._send({ action: 'ping' })
      } else {
        this._stopHeartbeat()
      }
    }, this.heartbeatTimeout)
  }

  private _stopHeartbeat(): void {
    if (this.heartbeatInterval) {
      clearInterval(this.heartbeatInterval)
      this.heartbeatInterval = null
    }
  }

  private _cleanup(): void {
    this._stopHeartbeat()
    if (this.ws) {
      this.ws.onopen = null
      this.ws.onmessage = null
      this.ws.onerror = null
      this.ws.onclose = null
      if (this.ws.readyState === WebSocket.OPEN || this.ws.readyState === WebSocket.CONNECTING) { // #23167: an abandoned handshake must not open beside its replacement
        this.ws.close(1000, 'cleanup')
      }
      this.ws = null
    }
  }
}

const liveEventService = new LiveEventService()

// Auto-connect after app initialization. #6692: connect only when a JWT is
// available, and reactively reconnect/disconnect as the user logs in or out.
// Pinia is only set up after main.ts mounts the app, so we defer the userStore
// lookup into the setTimeout callback rather than reading it at module top.
if (typeof window !== 'undefined') {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any -- one-time init flag on window with no type definition
  const win = window as any

  if (!win._autobotLiveEventInitialized) {
    win._autobotLiveEventInitialized = true

    // Subscribe to the global channel up-front. Subscriptions queue until the
    // socket opens, so this is safe before any connect() call.
    liveEventService.subscribe('global', (event) => {
      logger.debug('Global live event received:', {
        event_type: event.event_type,
        event_id: event.event_id,
      })
    })

    const tryConnect = () => {
      if (
        !liveEventService.isConnected.value &&
        liveEventService.connectionState.value !== 'connecting'
      ) {
        liveEventService.connect().catch((error: unknown) => {
          logger.error('LiveEventService connection failed:', error)
        })
      }
    }

    // #9693: whenPiniaReady guards against the timer firing before
    // app.use(pinia) (slow mount) or after Pinia is gone (test teardown),
    // where useUserStore() would throw an uncaught "no active Pinia" error.
    whenPiniaReady(() => {
      const userStore = useUserStore()
      tryConnect()
      onCompanySwitch(() => {
        liveEventService.disconnect()
        tryConnect()
      })
      // React to login (token appears) and logout (token cleared).
      watch(
        () => userStore.authState.token,
        (token, previous) => {
          if (token && !previous) {
            tryConnect()
          } else if (!token && previous) {
            liveEventService.disconnect()
          }
        },
      )
    }, 1000)
  }
}

export default liveEventService
export { LiveEventService }
