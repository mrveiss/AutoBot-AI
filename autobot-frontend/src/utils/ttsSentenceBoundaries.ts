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
 * without the final period, per locale that writes them with a period. One
 * table serves every reply: the splitter does not know the reply's language,
 * and an entry is an abbreviation in its own language. Only title prefixes and
 * "for example"-style forms are listed; words that often end a sentence
 * ("etc.", "Inc.", "Jr.", "St.", units such as "ms.") are left out, so a real
 * sentence end is never merged away.
 */
const ABBREVIATIONS: Readonly<Record<string, readonly string[]>> = {
  en: ['mr', 'mrs', 'dr', 'prof', 'vs', 'e.g', 'i.e', 'approx', 'cf'],
  de: ['z.b', 'bzw', 'd.h', 'vgl', 'nr'],
  lv: ['piem', 't.i', 't.sk', 'plkst'],
  fr: ['mme', 'mlle', 'p.ex'],
  es: ['sra', 'srta', 'p.ej', 'aprox'],
  pt: ['sra', 'dra', 'p.ex'],
  pl: ['np', 'tzn'],
}
const ABBREVIATION_SET = new Set(Object.values(ABBREVIATIONS).flat())

// Terminators that need whitespace after them: Latin . ! ? and the ellipsis,
// the Arabic question mark and the Urdu full stop; then any closing quotes or brackets.
// Both patterns start only at the first character of a terminator run, so a long
// unfinished run is scanned once, not once per position (linear, not quadratic).
const SPACED_TERMINATOR = /(?<![.!?…؟۔])[.!?…؟۔]+["'”’)\]]*(\s+)/g
// CJK and full-width terminators end a sentence with no space after them. The
// whole terminator-and-closer run must be followed by a character outside it,
// so a run at the end of a slice is held whole until the next slice shows it is
// complete (it never backtracks to split a closer off). The full-width period
// is left out: it is also the full-width decimal point ("３．１４").
const CJK_TERMINATOR = /(?<![。！？])[。！？]+[」』”’)）\]]*(?![。！？」』”’)）\]])(\s*)(?=\S)/g

/** The word before a terminator run starting at `at`, lowercased, without leading quotes or brackets. */
function wordBefore(text: string, at: number): string {
  const word = /\S*$/.exec(text.slice(Math.max(0, at - 24), at))?.[0] ?? ''
  return word.replace(/^["'“‘([]+/, '').toLowerCase()
}

/** Is the spaced-terminator match at `index` (run `run`, whitespace `ws` ending at `next`) a real sentence end? */
function endsSentence(text: string, index: number, run: string, ws: string, next: number): boolean {
  if (/[!?؟]/.test(run) || ws.includes('\n')) return true // a question, an exclamation or a line break ends it
  if (run === '.' && ABBREVIATION_SET.has(wordBefore(text, index))) return false
  const following = text.charAt(next)
  // An ellipsis at the end of a slice waits for the next word: "I think... " may go on with "maybe".
  // A full stop (Latin or Urdu) completes the sentence and is committed at once.
  if (following === '') return run === '.' || run === '۔'
  // A period or ellipsis followed by a lowercase word continues the sentence ("e.g. this", "Wait... what").
  // A script without case (Arabic, CJK, Hebrew) has lower === upper, so it counts as a sentence start.
  return following === following.toUpperCase() || following.toLowerCase() === following.toUpperCase()
}

/** Every sentence boundary in `text`, in order. */
export function findSentenceBoundaries(text: string): SentenceBoundary[] {
  const found: SentenceBoundary[] = []
  for (const m of text.matchAll(SPACED_TERMINATOR)) {
    const at = m.index ?? 0
    const run = /^[.!?…؟۔]+/.exec(m[0])?.[0] ?? ''
    const next = at + m[0].length
    if (endsSentence(text, at, run, m[1], next)) found.push({ end: next - m[1].length, next })
  }
  for (const m of text.matchAll(CJK_TERMINATOR)) {
    const next = (m.index ?? 0) + m[0].length
    found.push({ end: next - m[1].length, next })
  }
  return found.sort((a, b) => a.end - b.end)
}

/**
 * Does `text` end in a period or ellipsis (plus closers)? Where no boundary was
 * found, such an ending is a held abbreviation or ellipsis whose sentence goes
 * on, so nothing may be cut right after it (#23313).
 */
export function endsWithHeldTerminator(text: string): boolean {
  return /[.…]["'”’)\]]*$/.test(text)
}
