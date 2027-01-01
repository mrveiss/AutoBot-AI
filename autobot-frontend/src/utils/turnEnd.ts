// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Does a sentence stop in the middle? (#13105) The words that mean "not finished yet" are data, per language, in
// turnEndWords.json. A language without a list holds nothing.

import words from './turnEndWords.json'

const UNFINISHED: Readonly<Record<string, readonly string[]>> = words

const listFor = (language: string): readonly string[] | undefined => UNFINISHED[language.toLowerCase().split('-')[0]]

/** True for a language whose sentences can be held: one with a list. */
export function hasEndWords(language: string): boolean {
  return listFor(language) !== undefined
}

/** True when the last word of `text` is one that a sentence does not end on. Digits are words. */
export function endsUnfinished(text: string, language: string): boolean {
  const list = listFor(language)
  if (!list || /[?!]\s*$/.test(text)) return false // a question or an exclamation is complete
  const last = text.toLowerCase().match(/[\p{L}\p{M}\p{N}'’]+/gu)?.at(-1)
  return last !== undefined && list.includes(last)
}
