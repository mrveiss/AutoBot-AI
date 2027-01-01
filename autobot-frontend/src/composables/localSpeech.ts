// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Speech recognised by AutoBot itself: record one utterance, send it to `/api/voice/transcribe` (#1329, #20094).
 * Shared by the voice conversation and the composer's dictation.
 */
import {
  DEFAULT_MAX_UTTERANCE_MS,
  getEnvPositiveInt,
  recordingName,
  recordUtterance as recordFrom,
  type UtteranceEvents,
  type UtteranceRecording,
} from '@autobot/ui'
import apiClient from '@/utils/ApiClient'
import appConfig from '@/config/AppConfig.js'
import { openMicStream } from '@/composables/micCapture'
import { createLogger } from '@/utils/debugUtils'
import {
  isQueuedAnswer,
  queuedNotice,
  refusalNotice,
  type TranscriptionNotice,
} from '@/composables/transcriber/queuedTranscription'

// The recorder itself is the kit's, which the SLM console records through too (#24114).
export { canRecord, isMicRefusal } from '@autobot/ui'
export type { UtteranceEvents, UtteranceRecording }

const logger = createLogger('localSpeech')

export const MAX_UTTERANCE_MS = getEnvPositiveInt(
  import.meta.env,
  'VITE_VOICE_MAX_UTTERANCE_MS',
  DEFAULT_MAX_UTTERANCE_MS,
)

/** The limit in whole minutes, for the message that names it. */
export const maxUtteranceMinutes = (): number => Math.max(1, Math.round(MAX_UTTERANCE_MS / 60000))

/** Record one utterance from this app's microphone capture. */
export function recordAppUtterance(events: UtteranceEvents): UtteranceRecording {
  return recordFrom(events, { open: openMicStream, maxMs: MAX_UTTERANCE_MS })
}

export interface SpokenText {
  text: string
  /** Why there is no text: refused, or left to a background run (#23731). */
  notice: TranscriptionNotice | null
}

/** The words in *audio*. */
export async function transcribeSpeech(audio: Blob, language: string, signal?: AbortSignal): Promise<SpokenText> {
  const form = new FormData()
  form.append('audio', audio, recordingName('speech', audio.type))
  if (language) form.append('language', language)
  const response = await apiClient.callRaw('post', '/api/voice/transcribe', {
    body: form,
    signal,
    timeout: appConfig.getTimeout('upload'), // the first request after a start also loads the model
  })
  if (!response.ok) {
    logger.warn('Transcribe failed:', response.status)
    return { text: '', notice: refusalNotice(response.status, await response.json().catch(() => null)) }
  }
  const data = await response.json()
  if (isQueuedAnswer(data)) return { text: '', notice: queuedNotice(data) }
  return { text: (data.text ?? '').trim(), notice: null }
}
