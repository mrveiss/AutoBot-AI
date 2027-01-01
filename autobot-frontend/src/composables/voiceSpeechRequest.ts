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
  type Sentence,
} from '@/composables/voiceSocketSentences'
import { saysNotConfigured } from '@/composables/voiceSpeechSetup'
import { textRefused } from '@/composables/voiceTextLimit'
import { requestSent } from '@/composables/voiceTiming'
import { getApiBase } from '@/config/ssot-config'
import { buildAuthenticatedWsSubprotocols } from '@/utils/buildAuthenticatedWsUrl'
import { createLogger } from '@/utils/debugUtils'
import { fetchWithAuth } from '@/utils/fetchWithAuth'

const logger = createLogger('voiceSpeechRequest')

/** The close code of a voice connection refused for the missing speak right (api/voice_stream.py). */
export const SPEECH_NOT_PERMITTED_CLOSE = 4003

/** The sign-in the server refused; another sign-in is asked again. */
let _refusedFor: string | null = null

const _signedIn = (): string => JSON.stringify(buildAuthenticatedWsSubprotocols() ?? null)

export function speechRefused(): boolean {
  return _refusedFor !== null && _refusedFor === _signedIn()
}

export function refuseSpeech(): void {
  if (speechRefused()) return // said once, whichever request met the refusal first
  _refusedFor = _signedIn()
  forgetSentences() // nothing will answer them, and they are not said to be lost
  notifySpeechNotPermitted()
}

/** The response whose audio is to be played; otherwise whether it failed with nothing said. */
export async function requestSpeech(sentence: Sentence, signal: AbortSignal): Promise<Response | boolean> {
  const { text, voiceId, language } = sentence
  const formData = new FormData()
  formData.append('text', text)
  if (voiceId) {
    formData.append('voice_id', voiceId)
  }
  if (language) {
    formData.append('language', language)
  }
  if (sentence.turnLanguage) {
    formData.append('turn_language', sentence.turnLanguage)
  }
  formData.append('stream', 'true')
  requestSent()
  const response = await fetchWithAuth(`${getApiBase()}/voice/synthesize`, { // fetchWithAuth retained: binary audio blob + FormData body — exempt (#6256)
    method: 'POST',
    body: formData,
    signal,
  }).catch((error: unknown) => {
    if (!signal.aborted) notifySpeechUnavailable() // #24149: the backend cannot be reached
    throw error
  })
  if (response.ok) return response
  logger.warn('TTS synthesize failed:', response.status)
  if (response.status === 403 && voiceId && (await response.text().catch(() => '')).includes(VOICE_NOT_OFFERED_CODE)) {
    dropRefusedVoice(voiceId)
    return requestSpeech({ ...sentence, voiceId: '' }, signal) // once: no voice named, none refused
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
