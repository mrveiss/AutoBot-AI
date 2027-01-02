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
import { shapeForSpeech, splitForSpeech } from '@/utils/ttsSentences'

/** Strip tool-call markup and shape for speech. */
export function _sanitizeForSpeech(text: string): string {
  // #18065: markup goes by PARSING — every regex form was defeatable and
  // `/<[^>]+>/g` ate prose (`a < b and c > d` -> `a  d`). Raw-text containers
  // (`textarea`, `xmp`, `iframe`, `noembed`, `noframes`) hold their contents as
  // TEXT, so a `<script>` inside one is no ELEMENT and was spoken literally.
  const withoutMarkers = stripProtocolTagsForSpeech(text)
  const parsed = new DOMParser().parseFromString(withoutMarkers, 'text/html')
  parsed
    .querySelectorAll('script, style, noscript, template, textarea, xmp, iframe, noembed, noframes')
    .forEach((el) => el.remove())
  let clean = parsed.body?.textContent ?? ''
  // #13102: markdown, URLs, paths and fenced code are shaped for speech
  clean = shapeForSpeech(clean, {
    url: i18n.global.t('voice.speech.url'),
    path: i18n.global.t('voice.speech.path'),
  })
  return clean
}

/** The spoken form of a reply: what fits one request, which the person is told when it is not all of it (#24405). */
export async function replyForSpeech(text: string): Promise<string> {
  const clean = _sanitizeForSpeech(text)
  const [beginning = ''] = splitForSpeech(clean, await speechTextLimit())
  if (beginning.length < clean.length) notifyReplyShortened()
  return beginning
}
