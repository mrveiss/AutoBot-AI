// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// What the page says when a reply cannot be spoken, and the voice check that decides it (#9999, #24149).
// "No voices installed" and "speech is not available right now" are different causes and different texts.

import { useToast } from '@autobot/ui'
import i18n, { activeLocale } from '@/i18n'
import type { ApiResourceOutcome } from '@/composables/useApiResource'
import { useVoiceProfiles } from '@/composables/useVoiceProfiles'
import { SPEECH_NOT_CONFIGURED_CODE } from '@/composables/voiceSpeechSetup'
import { signInNow } from '@/composables/voiceSignIn'
import { createLogger } from '@/utils/debugUtils'
import { languageDisplayName } from '@/utils/languageDisplayName'

const logger = createLogger('voiceOutputNotices')

/** Each notice is shown at most once in this window, so a burst of per-sentence calls says it once. */
export const NOTICE_COOLDOWN = 30_000
/** A voice list that fails again within this time of its last failure counts as failing repeatedly. */
const VOICE_LIST_FAILURE_MEMORY = 10 * 60_000

let _noVoicesNotifiedAt = 0
let _unavailableNotifiedAt = 0
let _voiceListFailures = 0
let _voiceListFailedAt = 0
let _tapHintNotifiedAt = 0
let _voiceNotOfferedAt = 0
let _textTooLongAt = 0
let _notConfiguredAt = 0
const _languagesNotSpoken = new Set<string>()

// #11802: shared in-flight voice-list fetch. useApiResource aborts the prior request on every new load(), so
// concurrent voice checks must await ONE fetch instead of racing and cancelling each other.
// #24385: one per sign-in, as its answer is about the person who asked.
let _voicesFetchInFlight: { by: string; outcome: Promise<ApiResourceOutcome> } | null = null

/** #9999: zero voices to synthesize with (e.g. no tts-worker in a small topology); without this, TTS is silent. */
export function notifyNoVoices(): void {
  const now = Date.now()
  if (now - _noVoicesNotifiedAt < NOTICE_COOLDOWN) return
  _noVoicesNotifiedAt = now
  logger.warn('TTS attempted with zero available voices')
  useToast().showToast(i18n.global.t('voice.noVoicesInstalled'), 'warning')
}

export function notifySpeechUnavailable(): void {
  const now = Date.now()
  if (now - _unavailableNotifiedAt < NOTICE_COOLDOWN) return
  _unavailableNotifiedAt = now
  logger.warn('TTS service cannot be reached')
  useToast().showToast(i18n.global.t('voice.speechUnavailable'), 'warning')
}

/** #23066: no speech provider is chosen on the SLM; a burst says so once. */
export function notifySpeechNotConfigured(): void {
  const now = Date.now()
  if (now - _notConfiguredAt < NOTICE_COOLDOWN) return
  _notConfiguredAt = now
  useToast().showToast(i18n.global.t('voice.speechNotConfigured'), 'warning')
}

/** #24385: a chosen voice that is not offered gave way to the default one; a burst says so once. */
export function notifyVoiceNotOffered(): void {
  const now = Date.now()
  if (now - _voiceNotOfferedAt < NOTICE_COOLDOWN) return
  _voiceNotOfferedAt = now
  useToast().showToast(i18n.global.t('voice.voiceNotOffered'), 'info')
}

/** #24405: the server refused a text as longer than one request may speak; a burst says so once. */
export function notifyTextTooLong(): void {
  const now = Date.now()
  if (now - _textTooLongAt < NOTICE_COOLDOWN) return
  _textTooLongAt = now
  useToast().showToast(i18n.global.t('voice.textTooLong'), 'warning')
}

/** #20113: a voice turn's language cannot be spoken; the reply stays on screen. Said once for each language. */
export function notifyLanguageNotSpoken(language: string): void {
  if (_languagesNotSpoken.has(language)) return
  _languagesNotSpoken.add(language)
  const name = languageDisplayName(language, activeLocale())
  useToast().showToast(i18n.global.t('voice.languageNotSpoken', { language: name }), 'warning')
}

/** #24405: only the beginning of a long reply is spoken; said for each reply it happens to. */
export function notifyReplyShortened(): void {
  useToast().showToast(i18n.global.t('voice.replyShortened'), 'info')
}

/** #13105: words held for the rest of a sentence will not be sent; they are shown so that nothing is lost unseen. */
export function notifyHeldWordsDropped(words: string): void {
  useToast().showToast(i18n.global.t('voice.heldWordsDropped', { words }), 'warning')
}

/** #24385: the voice connection refused this person; the caller asks no more, so this is said once. */
export function notifySpeechNotPermitted(): void {
  useToast().showToast(i18n.global.t('voice.speechNotPermitted'), 'warning')
}

/** #12503: the browser blocks sound until a gesture; a burst of chunks says so once. */
export function notifyTapToEnableAudio(): void {
  const now = Date.now()
  if (now - _tapHintNotifiedAt < NOTICE_COOLDOWN) return
  _tapHintNotifiedAt = now
  logger.warn('AudioContext suspended at playback — awaiting user gesture to unlock')
  useToast().showToast(i18n.global.t('voice.tapToEnableAudio'), 'info')
}

/** One aborted or failed request shows nothing (#11802); a list that keeps failing is said (#24149). */
function _recordListOutcome(outcome: ApiResourceOutcome): void {
  if (outcome.ok) {
    _voiceListFailures = 0
    return
  }
  if (outcome.aborted) return
  if (outcome.error?.message.endsWith(SPEECH_NOT_CONFIGURED_CODE)) {
    notifySpeechNotConfigured() // #23066: said at once, as no later failure would say why
    return
  }
  const now = Date.now()
  _voiceListFailures = now - _voiceListFailedAt < VOICE_LIST_FAILURE_MEMORY ? _voiceListFailures + 1 : 1
  _voiceListFailedAt = now
  if (_voiceListFailures > 1) notifySpeechUnavailable()
}

/** The present sign-in's one voice-list fetch, started here if there is none; its outcome counts once (#24149). */
function _sharedVoiceFetch(fetchVoices: () => Promise<ApiResourceOutcome>): Promise<ApiResourceOutcome> {
  const by = signInNow()
  if (_voicesFetchInFlight?.by === by) return _voicesFetchInFlight.outcome
  const outcome: Promise<ApiResourceOutcome> = fetchVoices()
    .then((answer) => {
      _recordListOutcome(answer)
      return answer
    })
    .finally(() => {
      if (_voicesFetchInFlight?.outcome === outcome) _voicesFetchInFlight = null
    })
  _voicesFetchInFlight = { by, outcome }
  return outcome
}

/**
 * #9999: Return true when at least one TTS voice is available, otherwise say why not and return false.
 * Lazily fetches the voice list once if it has not been loaded yet (it is normally only populated by the
 * settings panel), so an empty list reflects a genuine zero-voices deployment rather than an unfetched cache.
 *
 * #11802: concurrent callers share ONE in-flight fetch. Per-sentence streaming calls speak() several times at
 * once; each check used to call fetchVoices() independently, and useApiResource's `abortPrior` default cancels
 * the previous in-flight request — so the checks aborted each other (nginx 499), left `voices` empty, and fired
 * the "no voices" message on a deployment whose voices were fine.
 *
 * #24385: a 403 on the list is the missing speak right, which *onRefused* is told.
 */
export async function hasVoicesAvailable(onRefused?: () => void): Promise<boolean> {
  const { voices, fetchVoices } = useVoiceProfiles()
  const by = signInNow()
  if (voices.value.length === 0) {
    const outcome = await _sharedVoiceFetch(fetchVoices)
    if (!outcome.ok) {
      if (outcome.error?.message.endsWith(' 403')) onRefused?.() // useFetchEndpoint: "fetchVoices returned 403"
      // A failed or aborted fetch is NOT evidence of a zero-voice deployment; the next call re-checks (#11802).
      logger.warn('fetchVoices did not complete during TTS voice check:', outcome)
      return voices.value.length > 0
    }
  }
  if (by !== signInNow()) return false // #24543: who asked is gone, and nothing is said to the next one
  if (voices.value.length === 0) {
    notifyNoVoices()
    return false
  }
  return true
}
