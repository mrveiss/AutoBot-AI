// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// What was asked of the voice socket since the last stop and has not ended, what an error frame means for it
// (#13299), and the socket audio still on its way to the timeline. Each sentence is known by the id sent with it,
// which the server echoes: the same text can be asked for twice.

import { notifySpeechUnavailable } from '@/composables/voiceOutputNotices'

/** The backend's code for a sentence that could not be synthesised. */
export const SPEECH_UNAVAILABLE_CODE = 'voice.speech_unavailable'

let _awaited: { id: string; text: string }[] = []
let _sent = 0
let _audioScheduled: Promise<void> = Promise.resolve()

const _at = (id: unknown): number => _awaited.findIndex((sentence) => sentence.id === id)

export function nextSentenceId(): string {
  return `s${++_sent}`
}

export function sentenceSent(id: string, text: string): void {
  _awaited.push({ id, text: text.trim() })
}

export function sentenceStarted(id: unknown): void {
  const at = _at(id)
  if (at > 0) _awaited.splice(0, at) // the server dropped the ones before it
}

export function sentenceEnded(id: unknown): void {
  const at = _at(id)
  if (at >= 0) _awaited.splice(at, 1)
}

/** A stop, a new reply, speech switched off or a closed socket: nothing sent before is waited for. */
export function forgetSentences(): void {
  _awaited = []
}

export function sentencesAwaited(): boolean {
  return _awaited.length > 0
}

/** A chunk from the socket that is being decoded; it never rejects. */
export function socketAudio(chunk: Promise<unknown>): void {
  _audioScheduled = Promise.all([_audioScheduled, chunk]).then(() => undefined)
}

/** After a stop: chunks still decoding are dropped, and one blocked by the browser may never finish. */
export function forgetSocketAudio(): void {
  _audioScheduled = Promise.resolve()
}

/** Resolves once every socket chunk received so far is on the timeline or dropped, or *signal* aborts. */
export function socketAudioScheduled(signal: AbortSignal): Promise<void> {
  const aborted = new Promise<void>((resolve) => signal.addEventListener('abort', () => resolve(), { once: true }))
  return Promise.race([_audioScheduled, aborted])
}

/** One not heard at all is said again; one that broke off is reported; one from before the last stop is neither. */
export function handleSentenceError(
  msg: { code?: unknown; sentence_id?: unknown; audio_sent?: unknown },
  sayAgain: (text: string) => void,
): void {
  const at = _at(msg.sentence_id)
  if (at < 0) return
  if (msg.code === 'sentence_queue_full') {
    _awaited.splice(at, 1) // refused: nothing will end it
    return
  }
  if (msg.audio_sent === false) sayAgain(_awaited[at].text)
  else notifySpeechUnavailable()
}
