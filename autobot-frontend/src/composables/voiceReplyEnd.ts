// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// A reply can be over without any audio (#24406), or with its last audio still being decoded. Speech output asks
// here after every change that could have ended what it owes, and whoever follows a reply watches the answer.

import { ref } from 'vue'
import { socketAudioScheduled } from '@/composables/voiceSocketSentences'

/** Counts the times nothing more was to come. */
export const speechSettled = ref(0)

/** Replies not yet on the socket or in the queue: nothing else shows that they are coming. */
let _preparing = 0

/** *sending* is a reply on its way to be said; *settled* runs once it is sent, queued or given up. */
export async function preparingReply(sending: Promise<void>, settled: () => void): Promise<void> {
  _preparing++
  try {
    await sending
  } finally {
    _preparing--
    settled()
  }
}

/** Count it when nothing is to come: *toCome* says what speech output still holds. */
export async function reportSettled(toCome: () => boolean): Promise<void> {
  await socketAudioScheduled(new AbortController().signal) // a chunk still decoding may yet sound
  if (_preparing > 0 || toCome()) return
  speechSettled.value++
}
