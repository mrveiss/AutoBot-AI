// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// What of an assistant's reply is said in a voice conversation (#1029).

import { notifyReplyShortened } from '@/composables/voiceOutputNotices'
import { speechTextLimit } from '@/composables/voiceTextLimit'
import { stripProtocolTagsForSpeech } from '@/utils/llmProtocolTags'
import { shapeForSpeech, splitForSpeech } from '@/utils/ttsSentences'

/** Reply message types that are spoken; thoughts, planning and debug are not. */
export const SPEAKABLE_TYPES = new Set(['response', 'message'])

/** *text* without tool-call markup and HTML: what sentences are cut from, before code blocks are dropped. */
export function plainText(text: string): string {
  // #18065: markup goes by PARSING — every regex form was defeatable and
  // `/<[^>]+>/g` ate prose (`a < b and c > d` -> `a  d`). Raw-text containers
  // (`textarea`, `xmp`, `iframe`, `noembed`, `noframes`) hold their contents as
  // TEXT, so a `<script>` inside one is no ELEMENT and was spoken literally.
  const withoutMarkers = stripProtocolTagsForSpeech(text)
  const parsed = new DOMParser().parseFromString(withoutMarkers, 'text/html')
  parsed
    .querySelectorAll('script, style, noscript, template, textarea, xmp, iframe, noembed, noframes')
    .forEach((el) => el.remove())
  return parsed.body?.textContent ?? ''
}

/** Strip tool-call markup and code blocks. */
export function _sanitizeForSpeech(text: string): string {
  // #13102: fenced code is not sent; the server shapes the rest (#21364)
  return shapeForSpeech(plainText(text))
}

/**
 * Lets through, sentence by sentence, what of one reply fits the text limit (#24405). The person is told once when
 * not all of it does; a first sentence longer than the limit is cut to it.
 */
export function speechBudget(): (sentence: string) => Promise<string> {
  let used = 0
  let full = false
  return async (sentence) => {
    if (full) return ''
    const limit = await speechTextLimit()
    const length = used ? used + 1 + sentence.length : sentence.length
    if (!limit || length <= limit) {
      used = length
      return sentence
    }
    full = true
    notifyReplyShortened()
    return used ? '' : (splitForSpeech(sentence, limit)[0] ?? '')
  }
}
