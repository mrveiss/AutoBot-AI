// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * One recording sent to AutoBot's own transcription, `POST /voice/transcribe` on the main backend (#24114).
 * A route without a transcript to give gets a message of the console's own; the server's text is never shown.
 */

import { getEnvPositiveInt, ownValue, recordingName } from '@autobot/ui'
import { createAutobotBackendClient } from '@/composables/useAutobotApi'

// The first request after a start also loads the speech model, so this is far longer than the client's default.
const TRANSCRIBE_TIMEOUT_MS = getEnvPositiveInt(import.meta.env, 'VITE_SLM_TRANSCRIBE_TIMEOUT_MS', 300_000)

const REFUSALS: Record<number, string> = {
  400: 'tools.admin.voiceSpeech.badRecording',
  403: 'tools.admin.voiceSpeech.forbidden',
  413: 'tools.admin.voiceSpeech.tooLarge',
  415: 'tools.admin.voiceSpeech.unsupportedType',
  429: 'tools.admin.voiceSpeech.tooMany',
  503: 'tools.admin.voiceSpeech.notConfigured',
}

export interface TranscriptionMessage {
  tone: 'info' | 'error'
  key: string
  params: Record<string, string | number>
}

export type Transcription = { text: string; message: null } | { text: ''; message: TranscriptionMessage }

interface AnswerBody {
  text?: string
  status?: string
  recording_id?: number
  detail?: { code?: string; recording_id?: number }
}

function noText(tone: 'info' | 'error', key: string, params: Record<string, string | number> = {}): Transcription {
  return { text: '', message: { tone, key, params } }
}

function refusal(status: number, body: AnswerBody | null): Transcription {
  const detail = body?.detail
  // A long recording was saved but could not be queued: say where it is.
  if (status === 503 && detail?.code === 'queue_unavailable' && typeof detail.recording_id === 'number') {
    return noText('error', 'tools.admin.voiceSpeech.queueUnavailable', { id: detail.recording_id })
  }
  return noText('error', ownValue(REFUSALS, status, 'tools.admin.voiceSpeech.transcribeFailedStatus'), { status })
}

/** Returns the function that sends one recording; call it from a component's setup. */
export function useSlmTranscription() {
  const client = createAutobotBackendClient()

  return async function transcribe(audio: Blob, language: string, signal: AbortSignal): Promise<Transcription> {
    const form = new FormData()
    form.append('audio', audio, recordingName('speech', audio.type))
    form.append('language', language)
    const response = await client.rawRequest('/voice/transcribe', {
      method: 'POST',
      body: form,
      signal,
      timeout: TRANSCRIBE_TIMEOUT_MS,
    })
    if (!response.ok) return refusal(response.status, await response.json().catch(() => null))
    const body = (await response.json()) as AnswerBody
    // 202: a long recording is left to a background run (#23731).
    if (body.status === 'queued' && typeof body.recording_id === 'number') {
      return noText('info', 'tools.admin.voiceSpeech.queued', { id: body.recording_id })
    }
    const text = (body.text ?? '').trim()
    return text ? { text, message: null } : noText('info', 'tools.admin.voiceSpeech.nothingHeard')
  }
}
