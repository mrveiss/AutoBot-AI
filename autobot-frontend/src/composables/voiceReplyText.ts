// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// What of an assistant's reply is said in a voice conversation (#1029).

import { notifyReplyShortened } from '@/composables/voiceOutputNotices'
import { speechTextLimit } from '@/composables/voiceTextLimit'
import i18n from '@/i18n'
import { stripProtocolTagsForSpeech } from '@/utils/llmProtocolTags'
import { shapeForSpeech, splitForSpeech, type SpeechPlaceholders } from '@/utils/ttsSentences'

/** Reply message types that are spoken; thoughts, planning and debug are not. */
export const SPEAKABLE_TYPES = new Set(['response', 'message'])

/** The localized words spoken in place of a URL or a file path. */
export function speechPlaceholders(): SpeechPlaceholders {
  return { url: i18n.global.t('voice.speech.url'), path: i18n.global.t('voice.speech.path') }
}

/** *text* without tool-call markup and HTML: what sentences are cut from, before they are shaped for speech. */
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

/** Strip tool-call markup and shape for speech. */
export function _sanitizeForSpeech(text: string): string {
  // #13102: markdown, URLs, paths and fenced code are shaped for speech
  return shapeForSpeech(plainText(text), speechPlaceholders())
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
