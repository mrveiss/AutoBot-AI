// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The one frontend word tokenizer (#22797), the counterpart of `autobot_shared/text_tokens.py`.
 *
 * JS `\w` is ASCII-only, so `/[^\w\s]/` strips every non-Latin letter. A word here is a maximal run of
 * letters, digits and combining marks (Devanagari vowel signs, Arabic harakat, NFD diacritics).
 */

export interface WordTokenOptions {
  /** Treat `_` as a separator (default true, as the backend); false keeps `snake_case` as one token. */
  splitUnderscore?: boolean
  /** Lower-case first (default true). */
  lowercase?: boolean
}

const SEPARATOR_SPLIT_UNDERSCORE = /[^\p{L}\p{N}\p{M}]+/u
const SEPARATOR_KEEP_UNDERSCORE = /[^\p{L}\p{N}\p{M}_]+/u

/** Word tokens of *text* in order, duplicates kept. */
export function wordTokenList(text: string, options: WordTokenOptions = {}): string[] {
  const { splitUnderscore = true, lowercase = true } = options
  const separator = splitUnderscore ? SEPARATOR_SPLIT_UNDERSCORE : SEPARATOR_KEEP_UNDERSCORE
  return (lowercase ? text.toLowerCase() : text).split(separator).filter(Boolean)
}
