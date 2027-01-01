// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Provision Store (#7096)
 *
 * Pinia store for fleet provisioning state. Lifts state out of
 * SetupWizardView so it survives:
 *   - Component unmount (user navigates to another page)
 *   - Browser tab refresh (state recovers from backend GET)
 *   - WebSocket disconnect (auto-falls back to polling)
 *
 * Architecture:
 *   - WS for live updates while open (low-latency)
 *   - Polling as fallback (handles tab background, network blips)
 *   - GET /provision-status on mount (resync after reload/navigation)
 *
 * Backend state lives in SLM API (api/setup_wizard.py:_provision_state)
 * which is currently in-memory only. Backend restart loses tracking
 * (filed as #7096 follow-up — Redis persistence).
 */

import { defineStore } from 'pinia'
import { ref, computed, onScopeDispose } from 'vue'
import { useSlmApi } from '@/composables/useSlmApi'
import { useDashboardPoller } from '@/composables/useDashboardPoller'
import { getConfig } from '@/config/ssot-config'
import i18n from '@/i18n'
import { createLogger } from '@autobot/ui'
import { readSlmToken } from '@/utils/authStorage'
import { failureText } from './fleetContext'

const logger = createLogger('ProvisionStore')

export type ProvisionStatus = 'idle' | 'running' | 'completed' | 'failed'

export interface ProvisionLogEntry {
  type: 'info' | 'task' | 'success' | 'error' | 'warning' | 'phase'
  message: string
}

const POLL_INTERVAL_MS = 3000
const HEARTBEAT_STALE_MS = 30000  // Clear stuck "Still running..." after 30s without WS update
const PHASE_LINE = /Provision Phase\s+(\S+):/

type ProvisionRead = Awaited<ReturnType<ReturnType<typeof useSlmApi>['getProvisionStatus']>>

export const useProvisionStore = defineStore('provision', () => {
  const api = useSlmApi()

  // ── State ───────────────────────────────────────────────────────────────
  const status = ref<ProvisionStatus>('idle')
  const stage = ref('')
  const elapsedSeconds = ref(0)
  const currentTask = ref('')
  const currentPhase = ref('')
  const completedPhases = ref<Set<string>>(new Set())
  const logs = ref<ProvisionLogEntry[]>([])
  const error = ref<string | null>(null)
  const startedAt = ref<number | null>(null)
  const finishedAt = ref<number | null>(null)
  const wsConnected = ref(false)
  /** Why the run's state or log could not be read; apart from `error`, which is the run's own. */
  const readError = ref<string | null>(null)

  // ── Computed ────────────────────────────────────────────────────────────
  const isRunning = computed(() => status.value === 'running')
  const isComplete = computed(() => status.value === 'completed')
  const isFailed = computed(() => status.value === 'failed')
  const isActive = computed(() => isRunning.value || isComplete.value || isFailed.value)
  const elapsedFormatted = computed(() => formatElapsed(elapsedSeconds.value))

  function formatElapsed(total: number): string {
    const seconds = Math.floor(total % 60)
    const minutes = Math.floor(total / 60)
    if (minutes === 0) return i18n.global.t('setupWizardView.elapsedSeconds', { seconds })
    if (minutes < 60) return i18n.global.t('setupWizardView.elapsedMinutes', { minutes, seconds })
    const hours = Math.floor(minutes / 60)
    return i18n.global.t('setupWizardView.elapsedHours', { hours, minutes: minutes % 60, seconds })
  }

  // ── Internal: WebSocket lifecycle ───────────────────────────────────────
  let ws: WebSocket | null = null
  /** How many of the server's lines of this run are held: the offset of the next read. */
  let linesSeen = 0
  /** The highest line a socket frame has named; above `linesSeen`, lines were missed. */
  let linesNamed = 0
  let runNumber = 0 // bumped by reset: a read of an earlier run is dropped
  let revision = 0 // bumped by every change to the run's data: an older snapshot is dropped
  let pollGeneration = 0 // bumped when polling starts or stops
  let pollInFlight: number | null = null
  let catchingUp: number | null = null
  let handoverDue = false // the socket takes over from a snapshot: what happened between is read
  let seenOnServer = false // the server has reported this run, so 'idle' means it lost it
  let lastWsMessageAt = 0
  let staleTaskTimer: number | null = null

  function connectWs(): void {
    if (ws?.readyState === WebSocket.OPEN || ws?.readyState === WebSocket.CONNECTING) {
      return
    }
    const cfg = getConfig()
    const apiPrefix = cfg.apiBaseUrl.startsWith('/') ? cfg.apiBaseUrl : ''
    const url = `${cfg.wsBaseUrl}${apiPrefix}/api/ws/provision`

    try {
      // The server closes a socket that offers no session; the events socket sends it the same way.
      const token = readSlmToken()
      ws = token ? new WebSocket(url, ['bearer', token]) : new WebSocket(url)
    } catch (e) {
      logger.error('Failed to open provision WebSocket', e)
      // Fall back to polling immediately, for a run still in progress only.
      if (isRunning.value) startPolling()
      return
    }
    wireSocket(ws)
  }

  function wireSocket(socket: WebSocket): void {

    socket.onopen = () => {
      logger.info('Provision WebSocket connected')
      wsConnected.value = true
      lastWsMessageAt = Date.now()
      stopPolling()
      startStaleTaskWatcher()
      if (handoverDue) void catchUp()
      handoverDue = false
    }
    socket.onmessage = handleWsMessage
    socket.onclose = () => {
      // A replaced socket can still report its close: it says nothing about the one in use.
      if (ws !== socket) return
      logger.debug('Provision WebSocket closed')
      ws = null
      wsConnected.value = false
      currentTask.value = '' // the last heartbeat is stale once its socket is gone
      stopStaleTaskWatcher()
      // Fall back to polling if provision is still running
      if (isRunning.value) {
        startPolling()
      }
    }
    socket.onerror = (err) => {
      logger.error('Provision WebSocket error', err)
    }
  }

  function disconnectWs(): void {
    if (ws) {
      ws.onclose = null  // Suppress fallback trigger
      ws.close()
      ws = null
    }
    wsConnected.value = false
    stopPolling()
    stopStaleTaskWatcher()
  }

  /** Append one log line; `heartbeat` only updates the current task. */
  function addLine(type: ProvisionLogEntry['type'] | 'heartbeat', message: string): void {
    if (type === 'heartbeat') {
      currentTask.value = message
      return
    }
    if (type === 'phase') {
      const m = message.match(PHASE_LINE)
      if (m) {
        if (currentPhase.value && currentPhase.value !== m[1]) completedPhases.value.add(currentPhase.value)
        currentPhase.value = m[1]
      }
      currentTask.value = ''
    } else if (type === 'task') {
      currentTask.value = ''
    }
    logs.value.push({ type, message })
  }

  /** Append the lines of a read that are not held yet; `total_lines` says where they end. */
  function addReadLines(result: ProvisionRead): void {
    const first = result.total_lines - result.lines.length
    for (const line of result.lines.slice(Math.max(0, linesSeen - first))) {
      addLine(PHASE_LINE.test(line) ? 'phase' : 'info', line)
    }
    linesSeen = Math.max(linesSeen, result.total_lines)
  }

  /**
   * Read on from the held offset: on taking over from a snapshot, and for lines the socket named
   * but did not deliver. The read also says how the run stands.
   */
  async function catchUp(): Promise<void> {
    const run = runNumber
    if (catchingUp === run) return
    catchingUp = run
    try {
      let before: number
      do {
        before = linesSeen
        const result = await api.getProvisionStatus(linesSeen)
        if (run !== runNumber) return
        applyPolled(result)
      } while (linesSeen < linesNamed && linesSeen > before)
    } catch (err) {
      if (run !== runNumber) return
      // The next frame or poll asks again from the same offset.
      readError.value = failureText(err, i18n.global.t('setupWizardView.provisionReadFailed'))
      logger.warn('Failed to read missed provision lines', err)
    } finally {
      if (catchingUp === run) catchingUp = null
    }
  }

  function handleLogFrame(msg: { log_type?: string; message: string; line?: number }): void {
    const type = (msg.log_type || 'info') as ProvisionLogEntry['type'] | 'heartbeat'
    // `line` is the server's offset of this line; a frame without one is not part of the server's log.
    if (typeof msg.line === 'number') {
      if (msg.line <= linesSeen) return // a read already brought it
      if (msg.line > linesSeen + 1) {
        if (type === 'heartbeat') currentTask.value = msg.message
        linesNamed = Math.max(linesNamed, msg.line)
        void catchUp()
        return
      }
      linesSeen = msg.line
    }
    addLine(type, msg.message)
  }

  function finish(outcome: 'completed' | 'failed', reason?: string | null): void {
    if (outcome === 'failed') {
      error.value = reason || i18n.global.t('setupWizardView.provisioningFailed')
    } else {
      if (currentPhase.value) completedPhases.value.add(currentPhase.value)
      currentTask.value = ''
    }
    status.value = outcome
    finishedAt.value = Date.now()
  }

  function handleStatusFrame(msg: { status?: string; stage?: string; elapsed_seconds?: number; error?: string }): void {
    stage.value = msg.stage || ''
    elapsedSeconds.value = Math.round(msg.elapsed_seconds || 0)

    if (msg.status === 'completed' || msg.status === 'failed') {
      finish(msg.status, msg.error)
      if (msg.status === 'failed' && error.value) logs.value.push({ type: 'error', message: error.value })
      disconnectWs()
    } else if (msg.status === 'running' && status.value === 'idle') {
      // Provision started elsewhere (e.g. from another tab) — pick up state
      status.value = 'running'
      startedAt.value = Date.now()
    }
  }

  function handleWsMessage(event: MessageEvent): void {
    lastWsMessageAt = Date.now()
    try {
      const msg = JSON.parse(event.data)
      if (msg.type === 'log') {
        revision++
        seenOnServer = true
        handleLogFrame(msg)
      } else if (msg.type === 'status') {
        revision++
        seenOnServer = true
        handleStatusFrame(msg)
      } else if (msg.type === 'ping') {
        ws?.send('pong')
      }
    } catch {
      // Ignore non-JSON messages
    }
  }

  // ── Internal: polling fallback ──────────────────────────────────────────
  // #19482: the shared dashboard policy. The poller lives in the store's scope, so it
  // outlives the wizard view (#7096); it stops after repeated failures and `pollingPaused`
  // lets the wizard show the paused alert, whose Retry calls `retryPolling`.
  const statusPoller = useDashboardPoller(pollProvisionStatus, POLL_INTERVAL_MS)
  const pollingPaused = computed(() => statusPoller.pausedOnErrors.value)

  /** Apply one read of the run that is still the current one, from the poller or a catch-up. */
  function applyPolled(result: ProvisionRead): void {
    revision++
    if (result.status === 'idle') {
      // A run the server had reported and no longer does (it restarted) is lost, not running. One it
      // never reported may only not have reached it yet.
      if (seenOnServer) reset()
      return
    }
    seenOnServer = true
    addReadLines(result)
    readError.value = null
    if (result.elapsed_seconds !== undefined) {
      elapsedSeconds.value = Math.round(result.elapsed_seconds)
    }
    if (result.status === 'completed' || result.status === 'failed') {
      finish(result.status, result.error)
      disconnectWs() // the server sends no closing frame to a late socket, so none is kept or opened
    }
  }

  /**
   * One poll tick; a failed read throws so the poller counts it. One read at a time per run of the
   * poller, and a read that resolves after its run was stopped is dropped.
   */
  async function pollProvisionStatus(): Promise<void> {
    const generation = pollGeneration
    if (pollInFlight === generation) return
    pollInFlight = generation
    try {
      const result = await api.getProvisionStatus(linesSeen)
      if (generation === pollGeneration) applyPolled(result)
    } finally {
      if (pollInFlight === generation) pollInFlight = null
    }
  }

  function startPolling(): void {
    if (statusPoller.isPolling.value) return
    logger.info('Starting provision polling fallback')
    pollGeneration++
    statusPoller.start('')
  }

  function stopPolling(): void {
    pollGeneration++
    statusPoller.stop()
  }

  /** Retry after the poller paused on failures; a connected socket already delivers the run. */
  function retryPolling(): void {
    if (wsConnected.value || statusPoller.isPolling.value) return
    logger.info('Restarting provision polling after a pause')
    pollGeneration++
    statusPoller.start('')
  }

  // ── Internal: stale-heartbeat watcher ───────────────────────────────────
  // If the WebSocket goes silent (browser tab backgrounded, network blip)
  // for longer than HEARTBEAT_STALE_MS, clear the stuck `currentTask` so
  // the UI doesn't display an outdated "Still running... [task]" line.
  function startStaleTaskWatcher(): void {
    if (staleTaskTimer !== null) return
    staleTaskTimer = window.setInterval(() => {
      if (currentTask.value && Date.now() - lastWsMessageAt > HEARTBEAT_STALE_MS) {
        logger.debug('Clearing stale heartbeat — no WS message for', Date.now() - lastWsMessageAt, 'ms')
        currentTask.value = ''
      }
    }, 5000) as unknown as number
  }

  function stopStaleTaskWatcher(): void {
    if (staleTaskTimer !== null) {
      clearInterval(staleTaskTimer)
      staleTaskTimer = null
    }
  }

  // ── Public actions ──────────────────────────────────────────────────────

  /**
   * Start a fresh provisioning run. Resets state and connects WS.
   * Caller is responsible for invoking the actual API to start the
   * backend playbook (this only sets up live tracking).
   */
  function start(): void {
    reset()
    status.value = 'running'
    startedAt.value = Date.now()
    connectWs()
  }

  function applyRestored(result: ProvisionRead): void {
    revision++
    seenOnServer = true
    logs.value = []
    linesSeen = 0
    addReadLines(result)
    if (result.elapsed_seconds !== undefined) {
      elapsedSeconds.value = Math.round(result.elapsed_seconds)
    }
    if (result.status === 'running') {
      status.value = 'running'
      startedAt.value = startedAt.value ?? Date.now()
      handoverDue = true
      connectWs() // reconnect for live updates
    } else if (result.status === 'completed' || result.status === 'failed') {
      finish(result.status, result.error)
      disconnectWs() // a finished run needs no socket, watcher or poller
    }
  }

  /**
   * Resync provision state from the backend. Call from any view's onMounted (or app-level setup)
   * to recover state after navigation, tab refresh, or backend restart. A snapshot that newer data
   * overtook while it was read is dropped. A failed read is recorded in `readError` and thrown.
   */
  async function restoreFromBackend(): Promise<void> {
    const before = revision
    readError.value = null
    let result: ProvisionRead
    try {
      result = await api.getProvisionStatus(0)
    } catch (err) {
      if (before === revision) {
        readError.value = failureText(err, i18n.global.t('setupWizardView.provisionReadFailed'))
      }
      throw err
    }
    if (before !== revision || !result.status) return
    // 'idle': no run on this server, or it was reset or lost in a restart.
    if (result.status === 'idle') reset()
    else applyRestored(result)
  }

  /**
   * Reset store to idle. Disconnects WS/polling. Use after the user
   * acknowledges a completed/failed run and is ready for a new one.
   */
  function reset(): void {
    disconnectWs()
    status.value = 'idle'
    stage.value = ''
    elapsedSeconds.value = 0
    currentTask.value = ''
    currentPhase.value = ''
    completedPhases.value = new Set()
    logs.value = []
    error.value = null
    startedAt.value = null
    finishedAt.value = null
    linesSeen = 0
    linesNamed = 0
    handoverDue = seenOnServer = false
    lastWsMessageAt = 0
    readError.value = null
    runNumber++
    revision++
  }

  // The poller stops with the store's scope; the socket and its watcher must too.
  onScopeDispose(disconnectWs)

  return {
    // State
    status,
    stage,
    elapsedSeconds,
    currentTask,
    currentPhase,
    completedPhases,
    logs,
    error,
    startedAt,
    finishedAt,
    wsConnected,
    readError,
    // Computed
    isRunning,
    isComplete,
    isFailed,
    isActive,
    elapsedFormatted,
    // Actions
    start,
    restoreFromBackend,
    reset,
    connectWs,
    disconnectWs,
    pollingPaused,
    retryPolling,
  }
})
