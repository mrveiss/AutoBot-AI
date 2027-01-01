// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Which of the microphone's frames go to the server (#22986). What the page would not act on is not sent, so that no
// recogniser is given it: a reply being made or spoken, speech behind one still being recognised in a language without
// end words, and the echo a reply leaves behind it. The last moments are kept, and go first once audio is taken again,
// so the start of what the person says is not lost.

import { ECHO_TAIL_MS } from '@/composables/voiceEndpointing'

/**
 * `open`: everything is sent. `reply`: nothing, until a voice is heard over it. `waiting`: nothing, until the words
 * awaited are here. `tail`: nothing, until a voice is heard after the echo of the reply has had its time.
 */
export type Taking = 'open' | 'reply' | 'waiting' | 'tail'

const BYTES_PER_MS = 32 // 16 kHz, 16-bit mono
export const PRE_ROLL_BYTES = 300 * BYTES_PER_MS
// A voice that goes on is kept whole, up to what the connection may send at once.
export const RUN_BYTES = 3800 * BYTES_PER_MS

export function createFrameGate(send: (frame: ArrayBuffer) => void, drop: () => void) {
  let taking: Taking = 'open'
  let kept: ArrayBuffer[] = []
  let keptBytes = 0
  let quietBytes = PRE_ROLL_BYTES // since the last voiced frame
  let tailSince = 0
  let tailPassed = false

  const passing = (): boolean => taking === 'open' || (taking === 'tail' && tailPassed)

  function clear(): void {
    kept = []
    keptBytes = 0
    quietBytes = PRE_ROLL_BYTES
  }

  function release(): void {
    const frames = kept
    clear()
    frames.forEach(send)
  }

  function keep(frame: ArrayBuffer, voiced: boolean): void {
    kept.push(frame)
    keptBytes += frame.byteLength
    quietBytes = voiced ? 0 : quietBytes + frame.byteLength
    // Over a reply only the last moments are kept: what came before them is the reply.
    const most = taking !== 'reply' && quietBytes < PRE_ROLL_BYTES ? RUN_BYTES : PRE_ROLL_BYTES
    while (keptBytes > most && kept.length > 1) keptBytes -= kept.shift()!.byteLength
  }

  function change(next: Taking): void {
    const passed = passing()
    taking = next
    tailSince = performance.now()
    tailPassed = false
    // Only when sending stops: the server then forgets the utterance that will not be finished.
    if (passed && !passing()) drop()
    if (next === 'open') release()
  }

  return {
    pass(frame: ArrayBuffer, next: Taking, voiced: boolean): void {
      if (next !== taking) change(next)
      if (passing()) return send(frame)
      keep(frame, voiced)
      // The frame must lie wholly after the echo's time: this is what the page's own detector let through (#1371).
      const after = performance.now() - tailSince >= ECHO_TAIL_MS + frame.byteLength / BYTES_PER_MS
      if (taking !== 'tail' || !voiced || !after) return
      tailPassed = true
      release()
    },
    /** A new connection: nothing is kept, and it is taken that everything was being sent. */
    reset(): void {
      taking = 'open'
      clear()
    },
  }
}
