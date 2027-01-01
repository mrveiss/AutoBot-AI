// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// What is asked of the speech routes, and what a refusal leaves behind (#24385): a voice that is not offered
// gives way to the default one, and a person the voice connection refuses is told once and not asked for again.

import {
  notifyLanguageNotSpoken,
  notifyNoVoices,
  notifySpeechNotConfigured,
  notifySpeechNotPermitted,
  notifySpeechUnavailable,
} from '@/composables/voiceOutputNotices'
import {
  LANGUAGE_NOT_SPOKEN_CODE,
  VOICE_NOT_OFFERED_CODE,
  dropRefusedVoice,
  forgetSentences,
  onSignInEnd,
  type Sentence,
} from '@/composables/voiceSocketSentences'
import { signInNow } from '@/composables/voiceSignIn'
import { saysNotConfigured } from '@/composables/voiceSpeechSetup'
import { textRefused } from '@/composables/voiceTextLimit'
import { requestSent } from '@/composables/voiceTiming'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('voiceSpeechRequest')

/** The close code of a voice connection refused for the missing speak right (api/voice_stream.py). */
export const SPEECH_NOT_PERMITTED_CLOSE = 4003

/** Sends the form to the synthesize route; the caller owns the transport, which must let *signal* end the body too. */
export type SpeechPost = (form: FormData, signal: AbortSignal) => Promise<Response>

/** The sign-in the server refused; another sign-in is asked again. */
let _refusedFor: string | null = null

export function speechRefused(): boolean {
  return _refusedFor !== null && _refusedFor === signInNow()
}

/**
 * Made when a connection or a request is made, and called when that one is refused: the refusal belongs to the
 * sign-in it was made with. False, with nothing recorded or said, when that sign-in is no longer the present one.
 */
export function speechRefusal(): () => boolean {
  const madeBy = signInNow()
  return () => {
    if (madeBy !== signInNow()) return false
    if (speechRefused()) return true // said once, whichever request met the refusal first
    _refusedFor = madeBy
    forgetSentences() // nothing will answer them, and they are not said to be lost
    notifySpeechNotPermitted()
    return true
  }
}

/** For a voice connection about to be made: *ended* closes it with its sign-in; the answer is for its refusal. */
export function connectionRefusal(ended: () => void): () => boolean {
  onSignInEnd(ended)
  return speechRefusal()
}

/**
 * Asks for the chunked variant (#13215): the backend then emits each ~250ms mini-WAV as the worker produces it, where
 * buffering the whole utterance made every spoken reply start after 4.7–10.1s of silence. A runtime without
 * ReadableStream support still gets the whole-blob response.
 */
function _speechForm({ text, voiceId, language, turnLanguage }: Sentence): FormData {
  const form = new FormData()
  form.append('text', text)
  if (voiceId) form.append('voice_id', voiceId)
  if (language) form.append('language', language)
  if (turnLanguage) form.append('turn_language', turnLanguage)
  form.append('stream', 'true')
  return form
}

/** The response whose audio is to be played; otherwise whether it failed with nothing said. */
export async function requestSpeech(sentence: Sentence, signal: AbortSignal, post: SpeechPost): Promise<Response | boolean> {
  if (speechRefused()) return false // said already
  const { voiceId, language } = sentence
  const refused = speechRefusal()
  requestSent()
  const response = await post(_speechForm(sentence), signal).catch((error: unknown) => {
    if (!signal.aborted) notifySpeechUnavailable() // #24149: the backend cannot be reached
    throw error
  })
  if (response.ok) return response
  logger.warn('TTS synthesize failed:', response.status)
  if (response.status === 403) {
    const answer = await response.text().catch(() => null)
    if (answer !== null && !answer.includes(VOICE_NOT_OFFERED_CODE)) {
      refused() // the missing speak right, as when the voice connection is refused
      return false
    }
    if (answer !== null && voiceId) {
      dropRefusedVoice(voiceId)
      return requestSpeech({ ...sentence, voiceId: '' }, signal, post) // once: no voice named, none refused
    }
  }
  if (response.status === 422 && (await response.text().catch(() => '')).includes(LANGUAGE_NOT_SPOKEN_CODE)) {
    notifyLanguageNotSpoken(language) // #20113
    return false
  }
  if (response.status === 503 && (await saysNotConfigured(response))) {
    notifySpeechNotConfigured() // #23066
    return false
  }
  // 503: unreachable (#24149). 404: no voices (#9999), unless it names one (#19866) or cannot be read.
  const missing = response.status === 404 ? await response.text().catch(() => null) : null
  if (response.status === 503) notifySpeechUnavailable()
  else if (response.status === 413) textRefused() // #24405
  else if (missing !== null && !missing.includes('voice.not_found')) notifyNoVoices()
  else return true // failed, and nothing was said
  return false
}
