// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// A reply that is over without any audio (#24406). The conversation leaves "speaking" when audio stops; a reply
// that never sounded has nothing to stop, so it is reported here, once.

import { ref, watch, type Ref } from 'vue'
import { socketAudioScheduled } from '@/composables/voiceSocketSentences'

/** Counts the replies that ended unheard; the conversation watches it. */
export const unheardReplies = ref(0)

/** A reply was asked for and has neither sounded nor been reported. */
let _open = false
/** Replies not yet on the socket or in the queue: nothing else shows that they are coming. */
let _preparing = 0
/** How many times speech was stopped: what was on its way before a stop ended with it. */
let _stops = 0

/** A stop ends what is on its way: the stop's own check reports it, and nothing of it is reported later. */
export function repliesStopped(): void {
  _stops++
  _preparing = 0
}

/** A new turn of the conversation: how an earlier reply ends is no longer reported. */
export function forgetReply(): void {
  _open = false
}

export function closeReplyOnAudio(isSpeaking: Ref<boolean>): void {
  watch(isSpeaking, (speaking) => { if (speaking) _open = false }, { flush: 'sync' })
}

/** *sending* is a reply on its way to be said; *settled* runs once it is sent, queued or given up. */
export async function preparingReply(sending: Promise<void>, settled: () => void): Promise<void> {
  const stops = _stops
  _open = true
  _preparing++
  try {
    await sending
  } finally {
    if (stops === _stops) {
      _preparing--
      settled()
    }
  }
}

/** Report the open reply when nothing of it is to come: *toCome* says what speech output still holds. */
export async function reportIfUnheard(toCome: () => boolean): Promise<void> {
  await socketAudioScheduled(new AbortController().signal) // a chunk still decoding may yet sound
  if (!_open || _preparing > 0 || toCome()) return
  _open = false
  unheardReplies.value++
}
