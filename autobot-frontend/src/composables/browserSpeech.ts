// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The browser's own speech recogniser, and the user's choice to use it (#20094).
 *
 * That recogniser may send the recording to the browser vendor's servers. Voice input therefore uses AutoBot's
 * own recognition (`localSpeech.ts`) unless the user has chosen the browser's in the voice
 * settings: it is never the default and never a fallback. {@link browserRecogniser} is the only place that hands
 * the recogniser out, so no voice mode can start it without that choice.
 */
import { ref } from 'vue'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('browserSpeech')

const STORAGE_KEY = 'autobot-browser-speech-engine'

/** Whether the user chose the browser's recogniser (default off). */
export const browserSpeechChosen = ref<boolean>(readStored())

function readStored(): boolean {
  try {
    return localStorage.getItem(STORAGE_KEY) === 'on'
  } catch {
    return false // storage unavailable: no choice on record, so the recording stays with AutoBot
  }
}

// Another tab flipping the switch applies here too. A null key is that tab's localStorage.clear().
if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('storage', (event) => {
    if (event.key === STORAGE_KEY || event.key === null) browserSpeechChosen.value = readStored()
  })
}

let offline = false // #1329: the recogniser reported no network (airgapped)

/** The recogniser had no network: AutoBot's own is used until the page reloads or the user chooses again. */
export function browserSpeechOffline(): void {
  logger.warn("The browser's speech engine has no network, using AutoBot's own")
  offline = true
}

/** Persist the user's choice. */
export function setBrowserSpeechChosen(on: boolean): void {
  offline = false
  browserSpeechChosen.value = on
  try {
    localStorage.setItem(STORAGE_KEY, on ? 'on' : 'off')
  } catch (error) {
    logger.warn('Could not store the speech engine preference', error)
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

/** A new browser recogniser, or null when the user has not chosen it, or it is absent or without network. */
export function browserRecogniser(): Recognition | null {
  if (!browserSpeechChosen.value || offline) return null
  const w = window as unknown as { SpeechRecognition?: RecognitionCtor; webkitSpeechRecognition?: RecognitionCtor }
  const Ctor = w.SpeechRecognition ?? w.webkitSpeechRecognition
  return Ctor ? new Ctor() : null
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
  return BCP47_TAGS[language] ?? language
}
