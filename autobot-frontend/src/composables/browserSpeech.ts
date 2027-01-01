// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The browser's own speech recogniser: the administrator's permission (#24219) and the user's choice (#20094).
 *
 * That recogniser may send the recording to the browser vendor's servers. Voice input therefore uses AutoBot's
 * own recognition (`localSpeech.ts`) unless an administrator has allowed the browser's for the installation and
 * the user has chosen it in the voice settings: it is never the default and never a fallback.
 * {@link browserRecogniser} is the only place that hands the recogniser out, so no voice mode can start it
 * without both.
 */
import { computed, ref } from 'vue'
import { createLogger } from '@/utils/debugUtils'
import { ownValue } from '@autobot/ui'

const logger = createLogger('browserSpeech')

const STORAGE_PREFIX = 'autobot-browser-speech-engine'

let storageKey: string | null = null // the signed-in user's; nobody's choice is kept without a user

/** Whether the signed-in user chose the browser's recogniser (default off). */
export const browserSpeechChosen = ref<boolean>(false)

/** The administrator's answer for the installation; null while it is not known, which allows nothing. */
export const browserSpeechAllowed = ref<boolean | null>(null)

let asked = 0 // only the newest question's answer counts

/** Ask AutoBot whether the browser's recogniser is allowed. One that cannot be asked allows nothing. */
export async function refreshBrowserSpeechAllowed(): Promise<void> {
  const question = ++asked
  let answer: boolean | null = null
  try {
    // Imported when needed: the user store imports this module, and the client is not wanted with it.
    const { default: apiClient } = await import('@/utils/ApiClient')
    const status = await apiClient.call('get', '/api/voice/speech-setup/status')
    answer = status.browser_recogniser_allowed === true
  } catch (error) {
    logger.warn("Could not ask whether the browser's speech recognition is allowed", error)
  }
  if (question === asked) browserSpeechAllowed.value = answer
}

/** Chosen by the user and allowed by the administrator. When this ends, a running recogniser is stopped. */
export const browserSpeechPermitted = computed(
  () => browserSpeechChosen.value && browserSpeechAllowed.value === true,
)

function readStored(): boolean {
  if (storageKey === null) return false
  try {
    return localStorage.getItem(storageKey) === 'on'
  } catch {
    return false // storage unavailable: no choice on record, so the recording stays with AutoBot
  }
}

/** Take the choice of *username*, or none after a sign-out: the next person has not chosen anything. */
export function browserSpeechFor(username: string | null): void {
  storageKey = username === null ? null : `${STORAGE_PREFIX}:${username}`
  browserSpeechChosen.value = readStored()
  asked++ // a question asked for the session before is void
  browserSpeechAllowed.value = null
  if (browserSpeechChosen.value) void refreshBrowserSpeechAllowed()
}

// Another tab flipping the switch applies here too. A null key is that tab's localStorage.clear().
if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('storage', (event) => {
    if (event.key !== storageKey && event.key !== null) return
    browserSpeechChosen.value = readStored()
    if (browserSpeechChosen.value) void refreshBrowserSpeechAllowed()
  })
}

const offline = ref(false) // #1329: the recogniser reported no network (airgapped)

/** The recogniser had no network: AutoBot's own is used until the page reloads or the user chooses again. */
export function browserSpeechOffline(): void {
  logger.warn("The browser's speech engine has no network, using AutoBot's own")
  offline.value = true
}

/** A withdrawal that cannot be written must not leave the old choice for the next page load. */
function forgetStoredChoice(key: string): void {
  try {
    localStorage.removeItem(key)
  } catch (error) {
    logger.error('The stored speech engine choice could not be removed', error)
  }
}

/** Persist the user's choice. One that cannot be stored holds until the page reloads. */
export function setBrowserSpeechChosen(on: boolean): void {
  offline.value = false
  browserSpeechChosen.value = on
  if (storageKey === null) return
  try {
    localStorage.setItem(storageKey, on ? 'on' : 'off')
  } catch (error) {
    logger.warn('Could not store the speech engine preference', error)
    if (!on) forgetStoredChoice(storageKey)
  }
}

// Minimal Web Speech API shapes (not in TS lib.dom): only the fields the voice composables read.
export interface SpeechResultEvent { resultIndex: number; results: SpeechRecognitionResultList }
export interface SpeechErrorEvent { error: string }
export interface Recognition {
  continuous: boolean
  interimResults: boolean
  lang: string
  onstart: (() => void) | null
  onresult: ((event: SpeechResultEvent) => void) | null
  onend: (() => void) | null
  onerror: ((event: SpeechErrorEvent) => void) | null
  start: () => void
  stop: () => void
  abort: () => void
}
type RecognitionCtor = new () => Recognition

/**
 * A new browser recogniser, or null when it is not allowed or not chosen, or is absent or without network.
 * Whoever chose it has the permission asked again here: a changed answer holds without a reload, and one that
 * was withdrawn stops the recogniser just handed out.
 */
export function browserRecogniser(): Recognition | null {
  if (browserSpeechChosen.value) void refreshBrowserSpeechAllowed()
  const Ctor = usableCtor()
  return Ctor ? new Ctor() : null
}

/** Whether voice input would use the browser's recogniser now. */
export function browserSpeechInUse(): boolean {
  return usableCtor() !== undefined
}

function usableCtor(): RecognitionCtor | undefined {
  if (!browserSpeechPermitted.value || offline.value) return undefined
  const w = window as unknown as { SpeechRecognition?: RecognitionCtor; webkitSpeechRecognition?: RecognitionCtor }
  return w.SpeechRecognition ?? w.webkitSpeechRecognition
}

/** Short language codes as the BCP-47 tags the browser's recogniser takes. */
const BCP47_TAGS: Record<string, string> = {
  en: 'en-US', de: 'de-DE', fr: 'fr-FR', es: 'es-ES',
  it: 'it-IT', pt: 'pt-BR', nl: 'nl-NL', ru: 'ru-RU',
  ja: 'ja-JP', ko: 'ko-KR', zh: 'zh-CN', ar: 'ar-SA',
  hi: 'hi-IN', pl: 'pl-PL', cs: 'cs-CZ', sv: 'sv-SE',
  da: 'da-DK', fi: 'fi-FI', nb: 'nb-NO', lv: 'lv-LV',
  lt: 'lt-LT', et: 'et-EE', uk: 'uk-UA', tr: 'tr-TR',
}

export function browserLanguageTag(language: string): string {
  return ownValue(BCP47_TAGS, language, language)
}
