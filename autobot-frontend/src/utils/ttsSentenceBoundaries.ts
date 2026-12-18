// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * AutoBot - AI-Powered Automation Platform
 * Author: mrveiss
 *
 * ttsSentenceBoundaries.ts - the rule table for where a spoken sentence ends (#23313).
 * The one boundary rule of the speech path: `extractCompleteSentences` and the
 * opening-chunk check in ttsSentences.ts both use it, so the two never disagree.
 */

/** A sentence boundary: the sentence ends at `end`; the next one starts at `next` (after the whitespace run). */
export interface SentenceBoundary {
  end: number
  next: number
}

/**
 * Abbreviations that end in a period but do not end a sentence, lowercased and
 * without the final period. One table for every shipped locale: the splitter
 * does not know the reply's language, and a word here is an abbreviation in
 * the language it belongs to. Words that often end a sentence ("etc.", "Inc.")
 * are left out on purpose.
 */
const ABBREVIATIONS: Readonly<Record<string, readonly string[]>> = {
  en: ['mr', 'mrs', 'ms', 'dr', 'prof', 'sr', 'jr', 'st', 'vs', 'e.g', 'i.e', 'approx', 'fig', 'cf', 'mt'],
  de: ['z.b', 'bzw', 'ca', 'd.h', 'nr', 'hr', 'fr', 'vgl'],
  lv: ['piem', 't.i', 't.sk', 'plkst', 'sk', 'doc'],
  fr: ['m', 'mme', 'mlle', 'p.ex', 'env'],
  es: ['sra', 'srta', 'p.ej', 'aprox'],
  pl: ['np', 'tzn', 'ul'],
}
const ABBREVIATION_SET = new Set(Object.values(ABBREVIATIONS).flat())

// Terminators that need whitespace after them: Latin . ! ? and the ellipsis,
// the Arabic question mark and the Urdu full stop; then any closing quotes or brackets.
const SPACED_TERMINATOR = /[.!?…؟۔]+["'”’)\]]*(\s+)/g
// CJK and full-width terminators end a sentence with no space after them; a
// following character is required, so a closing bracket still to come stays attached.
const CJK_TERMINATOR = /[。！？．]+[」』"”’)）\]]*(\s*)(?=\S)/g

/** The word before a terminator run starting at `at`, lowercased, without leading quotes or brackets. */
function wordBefore(text: string, at: number): string {
  const word = /\S*$/.exec(text.slice(0, at))?.[0] ?? ''
  return word.replace(/^["'“‘(\[]+/, '').toLowerCase()
}

/** Is the spaced-terminator match at `index` (run `run`, whitespace ending at `next`) a real sentence end? */
function endsSentence(text: string, index: number, run: string, next: number): boolean {
  if (/[!?؟]/.test(run)) return true // an exclamation or question always ends the sentence
  if (run === '.' && ABBREVIATION_SET.has(wordBefore(text, index))) return false
  const following = text.charAt(next)
  // A period or ellipsis followed by a lowercase word continues the sentence ("e.g. this", "Wait... what").
  return following === '' || following === following.toUpperCase() || following.toLowerCase() === following.toUpperCase()
}

/** Every sentence boundary in `text`, in order. */
export function findSentenceBoundaries(text: string): SentenceBoundary[] {
  const found: SentenceBoundary[] = []
  for (const m of text.matchAll(SPACED_TERMINATOR)) {
    const at = m.index ?? 0
    const run = /^[.!?…؟۔]+/.exec(m[0])?.[0] ?? ''
    const next = at + m[0].length
    if (endsSentence(text, at, run, next)) found.push({ end: next - m[1].length, next })
  }
  for (const m of text.matchAll(CJK_TERMINATOR)) {
    const next = (m.index ?? 0) + m[0].length
    found.push({ end: next - m[1].length, next })
  }
  return found.sort((a, b) => a.end - b.end)
}
