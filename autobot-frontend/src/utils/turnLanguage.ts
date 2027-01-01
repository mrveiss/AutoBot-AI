// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// What a voice turn's language is (#20113), and the line said about it. It imports no store and no preference, so
// the transcription and the notices can use it alone.

import { ref } from 'vue'

export type TurnLanguageSource = 'spoken' | 'carried' | 'preference' | 'named'

export interface TurnLanguage {
  code: string
  source: TurnLanguageSource
  /** The audio's most likely language, when the server could ask. */
  heard?: string
}

/** A line by the transcript about the language; null when there is nothing to say. */
export interface LanguageNotice {
  messageKey: 'chat.voice.languageUnclear' | 'chat.voice.browserLanguage'
  code: string
}

export const languageNotice = ref<LanguageNotice | null>(null)

const SOURCES: readonly string[] = ['spoken', 'carried', 'preference', 'named']

/** `lv` of `lv-LV`; '' for anything that is not a language code. */
export function baseCode(value: unknown): string {
  const code = typeof value === 'string' ? value.toLowerCase().split(/[-_]/)[0] : ''
  return /^[a-z]{2,3}$/.test(code) ? code : ''
}

/** The turn's language in a transcribe answer; null when it names none. */
export function answeredLanguage(data: Record<string, unknown>): TurnLanguage | null {
  const code = baseCode(data.turn_language)
  const source = String(data.turn_language_source)
  if (!code || !SOURCES.includes(source)) return null
  return { code, source: source as TurnLanguageSource, heard: baseCode(data.turn_language_heard) }
}

/** What the page's own message of a voice turn carries, as the server stores it: a save from the page keeps it. */
export function turnMetadata(options?: Record<string, unknown>): { metadata?: Record<string, unknown> } {
  const { turn_language, turn_language_source } = options ?? {}
  return turn_language ? { metadata: { turn_language, turn_language_source } } : {}
}
