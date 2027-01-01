// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * One utterance recorded in the browser, for AutoBot's own transcription (#1329, #20094, #24114).
 *
 * Both apps record through this. Each one says how its microphone is opened and how long an utterance may be.
 */

// In order of preference: Safari records none of the WebM kinds.
const RECORDING_TYPES = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4']

// A press that is forgotten must not record until the tab is closed. Well under the length the server leaves to a
// background run (AUTOBOT_AUDIO_DECODE_MAX_SECONDS, 10 minutes by default). Apps let the build override it.
export const DEFAULT_MAX_UTTERANCE_MS = 300_000

export interface UtteranceEvents {
  /** The microphone is open and recording. */
  started: () => void
  /** The utterance reached the length limit and ends here; `finished` follows. */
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

export interface UtteranceSource {
  /** Open the microphone. */
  open: () => Promise<MediaStream>
  /** The length at which an utterance ends by itself. */
  maxMs: number
}

export function canRecord(): boolean {
  return typeof MediaRecorder !== 'undefined'
}

/** The microphone was refused, or there is none. */
export function isMicRefusal(error: Error): boolean {
  return error.name === 'NotAllowedError' || error.name === 'NotFoundError'
}

/**
 * *base* with the extension of what the recorder made: not every browser records WebM, and the server refuses a
 * recording that is not what its name says (#17993). A type that is not listed gets no extension, so it claims nothing.
 */
export function recordingName(base: string, type: string): string {
  const kind = /^audio\/(webm|mp4|ogg|wav)\b/.exec(type)?.[1]
  return kind ? `${base}.${kind}` : base
}

/** Record until `finish()`, `cancel()` or the length limit. Both calls work while the browser still asks, too. */
export function recordUtterance(events: UtteranceEvents, source: UtteranceSource): UtteranceRecording {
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
      stream = await source.open()
      if (ended) return release() // given up while the browser was asking
      recorder = startRecorder(stream, (audio) => {
        release()
        ended = true
        events.finished(audio.size > 0 ? audio : null)
      })
      limit = setTimeout(() => {
        events.limitReached()
        finish()
      }, source.maxMs)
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
