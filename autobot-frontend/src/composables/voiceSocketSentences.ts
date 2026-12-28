// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// What was asked of the voice socket since the last stop and has not ended, and what an error frame means for it
// (#13299). The server speaks the sentences in the order they were sent.

import { notifySpeechUnavailable } from '@/composables/voiceOutputNotices'

/** The backend's code for a sentence that could not be synthesised. */
export const SPEECH_UNAVAILABLE_CODE = 'voice.speech_unavailable'

let _awaited: string[] = []
let _current: string | null = null

export function sentenceSent(text: string): void {
  _awaited.push(text.trim())
}

export function sentenceStarted(text: string): void {
  _current = text
  const at = _awaited.indexOf(text)
  if (at > 0) _awaited.splice(0, at) // the server dropped the ones before it
}

export function sentenceEnded(): void {
  if (_current !== null && _awaited[0] === _current) _awaited.shift()
  _current = null
}

/** A stop, a new reply, speech switched off or a closed socket: nothing sent before is waited for. */
export function forgetSentences(): void {
  _awaited = []
  _current = null
}

export function sentencesAwaited(): boolean {
  return _awaited.length > 0
}

/** One not heard at all is said again; one that broke off is reported; one from before the last stop is neither. */
export function handleSentenceError(
  msg: { code?: unknown; text?: unknown; audio_sent?: unknown },
  sayAgain: (text: string) => void,
): void {
  if (msg.code === 'sentence_queue_full') {
    _awaited.pop() // the newest send was refused: nothing will end it
    return
  }
  if (typeof msg.text !== 'string' || !_awaited.includes(msg.text)) return
  if (msg.audio_sent === false) sayAgain(msg.text)
  else notifySpeechUnavailable()
}
