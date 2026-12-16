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
 */

export interface DeltaFrame {
  content?: string
  metadata?: { content_mode?: string; seq?: number } & Record<string, unknown>
}

interface MessageState {
  text: string
  nextSeq: number
  waiting: Map<number, string>
  finalized: boolean
}

const FIRST_SEQ = 1

export class DeltaAssembler {
  private states = new Map<string, MessageState>()

  /** The text to show for `key` after `frame`, or null when nothing changed (buffered or duplicate frame). */
  apply(key: string, frame: DeltaFrame): string | null {
    const mode = frame.metadata?.content_mode
    const content = frame.content ?? ''
    if (mode === 'final' || mode === 'replace') return this.replace(key, content, mode === 'final')
    if (mode !== 'delta') return this.replace(key, content, false) // cumulative fallback
    return this.append(this.state(key), frame.metadata?.seq, content)
  }

  private state(key: string): MessageState {
    let state = this.states.get(key)
    if (!state) {
      state = { text: '', nextSeq: FIRST_SEQ, waiting: new Map(), finalized: false }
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
    state.waiting.set(seq, content)
    if (seq !== state.nextSeq) return null // gap: wait for the missing frames
    while (state.waiting.has(state.nextSeq)) {
      state.text += state.waiting.get(state.nextSeq)
      state.waiting.delete(state.nextSeq)
      state.nextSeq += 1
    }
    return state.text
  }
}
