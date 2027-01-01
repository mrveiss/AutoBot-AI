// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// One connection of the server's live audio channel (#22986): `start` first, audio only after `ready`, never faster
// than it is spoken. It knows nothing of the conversation; what the messages mean is for the caller.

import { getEnvPositiveInt } from '@autobot/ui'
import { getBackendWsUrl } from '@/config/ssot-config'
import { RUN_BYTES } from '@/composables/voiceFrameGate'
import { buildAuthenticatedWsSubprotocols } from '@/utils/buildAuthenticatedWsUrl'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('voiceAudioSocket')

const PCM_RATE = 16000
const PCM_BYTES_PER_SECOND = PCM_RATE * 2
const READY_TIMEOUT_MS = getEnvPositiveInt(import.meta.env, 'VITE_VOICE_AUDIO_READY_TIMEOUT_MS', 15000)
// The server closes a channel that hears nothing for a minute.
const PING_MS = getEnvPositiveInt(import.meta.env, 'VITE_VOICE_AUDIO_PING_MS', 20000)
// How far audio may run ahead of the clock: what the page kept back goes at once. The server allows 5 seconds.
const AHEAD_SECONDS = 4
// What the page kept back is sent in one loop, in which nothing can leave: that much may wait, and a second more.
// Beyond it the connection is not keeping up.
const MAX_BUFFERED_BYTES = RUN_BYTES + PCM_BYTES_PER_SECOND

export interface ChannelMessage {
  type: string
  utterance?: number
  text?: string
  code?: string
  [field: string]: unknown
}

export interface VoiceAudioEvents {
  /** The server takes audio from now on. */
  ready: () => void
  message: (message: ChannelMessage) => void
  /** Audio is being left out because the connection does not keep up; said once for each stall. */
  stalled: () => void
  /** The connection ended without `close()` being called. */
  closed: (code: number, reason: string) => void
}

export interface VoiceAudioSocket {
  audio: (frame: ArrayBuffer) => void
  control: (message: Record<string, unknown>) => void
  /** Nothing is reported after this. */
  close: () => void
}

function parse(data: unknown): ChannelMessage | null {
  try {
    const message = JSON.parse(String(data))
    return typeof message?.type === 'string' ? message : null
  } catch (error) {
    logger.warn('A message of the live audio channel could not be read', error)
    return null
  }
}

/** Audio may go out as fast as it is spoken, not faster: what arrives in a burst is left out. */
function createPacer() {
  let allowance = AHEAD_SECONDS
  let at = performance.now()
  return (bytes: number): boolean => {
    const now = performance.now()
    allowance = Math.min(AHEAD_SECONDS, allowance + (now - at) / 1000)
    at = now
    const seconds = bytes / PCM_BYTES_PER_SECOND
    if (seconds > allowance) return false
    allowance -= seconds
    return true
  }
}

export function openVoiceAudioSocket(start: Record<string, unknown>, events: VoiceAudioEvents): VoiceAudioSocket {
  const url = `${getBackendWsUrl()}/api/voice/stream/audio`
  // The route authenticates; the bearer subprotocol carries the token (#17004)
  const ws = new WebSocket(url, buildAuthenticatedWsSubprotocols() ?? undefined)
  const admits = createPacer()
  let done = false
  let ready = false
  let stalled = false
  let ping: ReturnType<typeof setInterval> | undefined
  const finish = (): void => {
    done = true
    clearTimeout(unready)
    clearInterval(ping)
  }
  const control = (message: Record<string, unknown>): void => {
    if (!done && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(message))
  }
  const ended = (code: number, reason: string): void => {
    if (done) return
    finish()
    events.closed(code, reason)
  }
  const unready = setTimeout(() => {
    logger.warn('The live audio channel did not become ready')
    ended(1006, '')
    ws.close()
  }, READY_TIMEOUT_MS)

  ws.onopen = () =>
    control({ type: 'start', sample_rate: PCM_RATE, encoding: 'pcm_s16le', channels: 1, ...start })
  ws.onclose = (event) => ended(event.code, event.reason)
  ws.onmessage = (event) => {
    const message = done ? null : parse(event.data)
    if (!message || message.type === 'pong') return
    if (message.type !== 'ready') return events.message(message)
    ready = true
    clearTimeout(unready)
    ping = setInterval(() => control({ type: 'ping' }), PING_MS)
    events.ready()
  }

  return {
    control: (message) => {
      if (ready) control(message)
    },
    audio(frame) {
      if (done || !ready || ws.readyState !== WebSocket.OPEN) return
      if (ws.bufferedAmount > MAX_BUFFERED_BYTES) {
        if (!stalled) events.stalled()
        stalled = true
        return
      }
      const admitted = admits(frame.byteLength)
      if (admitted) ws.send(frame)
      else if (!stalled) events.stalled()
      stalled = !admitted
    },
    close() {
      if (done) return
      finish()
      ws.close(1000)
    },
  }
}
