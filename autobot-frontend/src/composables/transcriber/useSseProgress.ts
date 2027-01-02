// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The progress stream of a recording's run. Read with `apiClient.callRaw`, because an EventSource cannot send the
 * login. The server reports each change of status, stage or share done and writes a comment line while nothing
 * changes. `percent` is null wherever the server does not know it.
 *
 * `live` is true only while events are arriving: whenever it is false the caller polls instead, so a refused,
 * buffered or dropped stream never leaves a page waiting.
 */
import { getEnvPositiveInt } from '@autobot/ui'
import { onUnmounted, ref } from 'vue'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import { readSseLines, sseData } from '@/utils/sseReader'

const logger = createLogger('useSseProgress')

const RETRY_MS = getEnvPositiveInt(import.meta.env, 'VITE_TRANSCRIBER_PROGRESS_RETRY_MS', 2000)
const MAX_RETRY_MS = 30000
/**
 * Silence after which a stream counts as stalled. The server writes at least a keepalive on every poll
 * (`AUTOBOT_TRANSCRIBER_PROGRESS_POLL_S`, 1 s by default), so this is several missed ones; keep it above that.
 */
const STALL_MS = getEnvPositiveInt(import.meta.env, 'VITE_TRANSCRIBER_PROGRESS_STALL_MS', 5000)

interface ProgressEvent {
  percent?: number
  step?: string
  stage?: string
  error?: boolean
}

export function useSseProgress(recordingId: number, onChange: () => void) {
  const step = ref('')
  const stage = ref('')
  const percent = ref<number | null>(null)
  const live = ref(false)
  let controller: AbortController | null = null
  let timer: ReturnType<typeof setTimeout> | null = null
  let delay = RETRY_MS
  let watchdog: ReturnType<typeof setTimeout> | null = null

  function stopWatching() {
    if (watchdog !== null) clearTimeout(watchdog)
    watchdog = null
  }

  function disconnect() {
    stopWatching()
    if (timer !== null) clearTimeout(timer)
    timer = null
    controller?.abort()
    controller = null
    live.value = false
  }

  /** False once the run has ended or cannot be followed: nothing more will come. */
  function take(line: string): boolean {
    const data = sseData(line)
    if (data === null) return true
    let event: ProgressEvent
    try {
      event = JSON.parse(data)
    } catch {
      return true // not a progress event
    }
    delay = RETRY_MS
    live.value = true
    // Progress within a run is shown here; only a change of state is worth reading the recording again.
    const changed = event.error || (event.step ?? step.value) !== step.value
    step.value = event.step ?? step.value
    stage.value = event.stage ?? ''
    percent.value = event.percent ?? null
    if (changed) onChange()
    return !(event.error || event.percent === 100)
  }

  function retry() {
    timer = setTimeout(open, delay)
    delay = Math.min(delay * 2, MAX_RETRY_MS)
  }

  /** (Re)start the wait for the next line: a stream that stalls without closing is given up and opened again. */
  function watchFor(own: AbortController) {
    stopWatching()
    watchdog = setTimeout(() => {
      if (own !== controller) return
      logger.warn('The progress stream went quiet')
      controller = null
      own.abort()
      live.value = false
      retry()
    }, STALL_MS)
  }

  /**
   * Read the body to its end. The client lets go of the signal once the headers are in, so aborting it closes
   * the connection only through the reader. A cancelled read ends like a finished one: the signal tells them apart.
   */
  async function consume(own: AbortController, body: ReadableStream<Uint8Array>): Promise<boolean> {
    const { signal } = own
    const reader = body.getReader()
    const cancel = () => {
      reader.cancel().catch((err) => logger.debug('The progress stream was already closed', err))
    }
    if (signal.aborted) {
      cancel()
      return false
    }
    signal.addEventListener('abort', cancel, { once: true })
    let ended = false
    try {
      await readSseLines(reader, (line) => {
        if (own !== controller) return false // given up meanwhile
        watchFor(own)
        ended = !take(line)
        return !ended
      })
    } finally {
      signal.removeEventListener('abort', cancel)
    }
    return ended
  }

  /** True when the stream is over for good, false when it is worth opening again. */
  async function read(own: AbortController): Promise<boolean> {
    const resp = await apiClient.callRaw('get', '/api/transcriber/recordings/{recording_id}/progress', {
      path: { recording_id: recordingId },
      headers: { Accept: 'text/event-stream' },
      signal: own.signal,
      keepSessionOn401: true, // a background stream never signs the reader out
    })
    if (!resp.ok || !resp.body) {
      logger.warn('The progress stream was refused', resp.status)
      return resp.status >= 400 && resp.status < 500
    }
    return consume(own, resp.body)
  }

  async function run(own: AbortController): Promise<void> {
    let over = false
    watchFor(own)
    try {
      over = await read(own)
    } catch (err) {
      if (!own.signal.aborted) logger.warn('The progress stream broke off', err)
    }
    if (own !== controller) return // closed, or replaced, meanwhile
    stopWatching()
    live.value = false
    if (!over) retry()
  }

  function open() {
    controller = new AbortController()
    void run(controller)
  }

  function connect() {
    disconnect()
    delay = RETRY_MS
    open()
  }

  onUnmounted(disconnect)
  return { step, stage, percent, live, connect, disconnect }
}
