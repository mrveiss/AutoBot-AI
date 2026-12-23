// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Rebuilds a reply's text from the backend's stream frames (#23258, contract: #23257).
 *
 * - `content_mode: "delta"` + `seq`: append only the new text, in `seq` order (1, 2, ...). A frame ahead of the
 *   next `seq` waits until the gap fills; a `seq` already applied or already waiting is dropped.
 * - `"final"` / `"replace"`: the frame's text replaces what was built (`final` is authoritative; a delta of a
 *   finalized message that arrives late is dropped).
 * - No `content_mode` (a backend without #23257): the frame carries the whole text so far, so it replaces.
 *
 * One `DeltaAssembler` per response stream; messages are keyed by their id.
 *
 * A stream that ends with no `final` (cancelled or aborted) shows only the contiguous prefix: text waiting past a
 * gap is never guessed into place. `reportUnfinished` logs such messages at end of stream.
 */

import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('DeltaAssembler')

/**
 * Most frames held while waiting for a missing seq. The backend bounds a held construct in chars
 * (AUTOBOT_CHAT_DELTA_HOLD_MAX_CHARS), not frames, so there is no frame bound to mirror. Past this the frame is
 * dropped (logged once per message) and the display waits for `final`, which replaces everything anyway.
 */
export const MAX_WAITING_FRAMES = 256

export interface DeltaFrame {
  content?: string
  metadata?: { content_mode?: string; seq?: number } & Record<string, unknown>
}

interface MessageState {
  text: string
  nextSeq: number
  waiting: Map<number, string>
  finalized: boolean
  overflowed: boolean
}

const FIRST_SEQ = 1

export class DeltaAssembler {
  private states = new Map<string, MessageState>()

  /** The text to show for `key` after `frame`, or null when nothing changed (buffered or duplicate frame). */
  apply(id: string | undefined, frame: DeltaFrame): string | null {
    const key = id ?? '' // frames of a message without a backend id share one text, as they share one fallback message
    const mode = frame.metadata?.content_mode
    const content = frame.content ?? ''
    if (mode === 'final' || mode === 'replace') return this.replace(key, content, mode === 'final')
    if (mode !== 'delta') return this.replace(key, content, false) // cumulative fallback
    return this.append(this.state(key), frame.metadata?.seq, content)
  }

  /** An empty frame that no text is shown for yet: only its seq is taken (an unmarked cumulative frame has none). */
  consumeEmpty(id: string | undefined, frame: DeltaFrame): void {
    if (frame.metadata?.content_mode) this.apply(id, frame)
  }

  private state(key: string): MessageState {
    let state = this.states.get(key)
    if (!state) {
      state = { text: '', nextSeq: FIRST_SEQ, waiting: new Map(), finalized: false, overflowed: false }
      this.states.set(key, state)
    }
    return state
  }

  private replace(key: string, content: string, final: boolean): string {
    const state = this.state(key)
    state.text = content
    state.waiting.clear()
    state.finalized = state.finalized || final
    return content
  }

  private append(state: MessageState, seq: number | undefined, content: string): string | null {
    if (state.finalized) return null
    if (seq === undefined) { // no seq to order by: arrival order is all there is
      state.text += content
      return state.text
    }
    if (seq < state.nextSeq || state.waiting.has(seq)) return null // duplicate
    if (seq !== state.nextSeq && state.waiting.size >= MAX_WAITING_FRAMES) return this.overflow(state, seq)
    state.waiting.set(seq, content)
    if (seq !== state.nextSeq) return null // gap: wait for the missing frames
    while (state.waiting.has(state.nextSeq)) {
      state.text += state.waiting.get(state.nextSeq)
      state.waiting.delete(state.nextSeq)
      state.nextSeq += 1
    }
    return state.text
  }

  private overflow(state: MessageState, seq: number): null {
    if (!state.overflowed) {
      state.overflowed = true
      logger.warn('Too many frames waiting for a gap; waiting for the final frame', { seq, nextSeq: state.nextSeq })
    }
    return null
  }

  /** At end of stream, logs each open message that still holds frames past a gap (the contiguous prefix stays shown). */
  reportUnfinished(): void {
    for (const [key, state] of this.states) {
      if (state.finalized || state.waiting.size === 0) continue
      logger.warn('Stream ended with frames past a gap and no final', { key, seqs: [...state.waiting.keys()] })
    }
  }
}
