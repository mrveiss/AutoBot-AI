// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Speech recognised by AutoBot itself: record one utterance, send it to `/api/voice/transcribe` (#1329, #20094).
 * Shared by the voice conversation and the composer's dictation.
 */
import { getEnvPositiveInt } from '@autobot/ui'
import apiClient from '@/utils/ApiClient'
import appConfig from '@/config/AppConfig.js'
import { openMicStream } from '@/composables/micCapture'
import { createLogger } from '@/utils/debugUtils'
import { recordingName } from '@/utils/recordingName'
import { answeredLanguage, type TurnLanguage } from '@/utils/turnLanguage'
import {
  isQueuedAnswer,
  queuedNotice,
  refusalNotice,
  type TranscriptionNotice,
} from '@/composables/transcriber/queuedTranscription'

const logger = createLogger('localSpeech')

// In order of preference: Safari records none of the WebM kinds.
const RECORDING_TYPES = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4']

// A press that is forgotten must not record until the tab is closed. Well under the length the server leaves to a
// background run (AUTOBOT_AUDIO_DECODE_MAX_SECONDS, 10 minutes by default).
export const MAX_UTTERANCE_MS = getEnvPositiveInt(import.meta.env, 'VITE_VOICE_MAX_UTTERANCE_MS', 300000)

export interface UtteranceEvents {
  /** The microphone is open and recording. */
  started: () => void
  /** The utterance reached MAX_UTTERANCE_MS and ends here; `finished` follows. */
  limitReached: () => void
  /** The recording after `finish()`, or null when nothing was recorded. */
  finished: (audio: Blob | null) => void
  failed: (error: Error) => void
}

export interface UtteranceRecording {
  /** End the utterance and hand over what was recorded. */
  finish: () => void
  /** Drop the recording; no event follows. */
  cancel: () => void
}

/** The limit in whole minutes, for the message that names it. */
export const maxUtteranceMinutes = (): number => Math.max(1, Math.round(MAX_UTTERANCE_MS / 60000))

export function canRecord(): boolean {
  return typeof MediaRecorder !== 'undefined'
}

/** The microphone was refused, or there is none. */
export function isMicRefusal(error: Error): boolean {
  return error.name === 'NotAllowedError' || error.name === 'NotFoundError'
}

/** Record until `finish()`, `cancel()` or the length limit. Both calls work while the browser still asks, too. */
export function recordUtterance(events: UtteranceEvents): UtteranceRecording {
  let recorder: MediaRecorder | null = null
  let stream: MediaStream | null = null
  let ended = false
  let limit: ReturnType<typeof setTimeout> | undefined
  const release = () => {
    clearTimeout(limit)
    stream?.getTracks().forEach((track) => track.stop())
  }
  const finish = () => {
    if (ended) return
    ended = true
    if (recorder) recorder.stop() // its onstop hands the recording over
    else events.finished(null)
  }

  const open = async (): Promise<void> => {
    try {
      stream = await openMicStream()
      if (ended) return release() // given up while the browser was asking
      recorder = startRecorder(stream, (audio) => {
        release()
        ended = true
        events.finished(audio.size > 0 ? audio : null)
      })
      limit = setTimeout(() => {
        events.limitReached()
        finish()
      }, MAX_UTTERANCE_MS)
      events.started()
    } catch (e) {
      release()
      if (ended) return
      ended = true
      events.failed(e instanceof Error ? e : new Error(String(e)))
    }
  }
  void open()

  return {
    finish,
    cancel: () => {
      ended = true
      if (recorder) recorder.onstop = null
      if (recorder && recorder.state !== 'inactive') recorder.stop()
      release()
    },
  }
}

function startRecorder(stream: MediaStream, onAudio: (audio: Blob) => void): MediaRecorder {
  const mimeType = RECORDING_TYPES.find((type) => MediaRecorder.isTypeSupported(type))
  const recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined)
  const chunks: Blob[] = []
  recorder.ondataavailable = (event) => {
    if (event.data.size > 0) chunks.push(event.data)
  }
  recorder.onstop = () => onAudio(new Blob(chunks, { type: recorder.mimeType || mimeType }))
  recorder.start()
  return recorder
}

export interface SpokenText {
  text: string
  /** Why there is no text: refused, or left to a background run (#23731). */
  notice: TranscriptionNotice | null
  /** A voice turn's one language (#20113); absent for dictation. */
  language?: TurnLanguage | null
}

/**
 * The words in *audio*. The interface language goes along as a hint only: nobody said it is the one spoken.
 * With *voiceTurn* the server also decides the turn's language, from the audio or the chat's *previous* one.
 * *unkept* (#20976): the server saves nothing of it, and refuses one long enough to be saved.
 */
export async function transcribeSpeech(
  audio: Blob,
  interfaceLanguage: string,
  signal?: AbortSignal,
  voiceTurn?: { previous: string; unkept?: boolean },
): Promise<SpokenText> {
  const form = new FormData()
  form.append('audio', audio, recordingName('speech', audio.type))
  if (interfaceLanguage) form.append('language_hint', interfaceLanguage)
  if (voiceTurn) form.append('voice_turn', 'true')
  if (voiceTurn?.previous) form.append('previous_language', voiceTurn.previous)
  if (voiceTurn?.unkept) form.append('keep_if_long', 'false')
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
  const text = (data.text ?? '').trim()
  return voiceTurn ? { text, notice: null, language: answeredLanguage(data) } : { text, notice: null }
}
