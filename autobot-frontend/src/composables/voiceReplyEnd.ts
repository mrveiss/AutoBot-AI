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

/** Replies not yet on the socket or in the queue, each with what ends its wait: nothing else shows they are coming. */
const _preparing = new Set<() => void>()

/** A stop ends what is on its way: the stop's own check reports it, and nothing of it is reported later. */
export function repliesStopped(): void {
  const waits = [..._preparing]
  _preparing.clear()
  waits.forEach((end) => end())
}

/** *sending* is a reply on its way to be said; *settled* runs once it is sent, queued or given up. Ends at a stop. */
export async function preparingReply(sending: Promise<void>, settled: () => void): Promise<void> {
  let end: () => void = () => undefined
  const stopped = new Promise<void>((resolve) => { end = resolve })
  _preparing.add(end)
  try {
    await Promise.race([sending, stopped])
  } finally {
    if (_preparing.delete(end)) settled()
  }
}

/** Count it when nothing is to come: *toCome* says what speech output still holds. */
export async function reportSettled(toCome: () => boolean): Promise<void> {
  await socketAudioScheduled(new AbortController().signal) // a chunk still decoding may yet sound
  if (_preparing.size > 0 || toCome()) return
  speechSettled.value++
}
