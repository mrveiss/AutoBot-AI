// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import type { InjectionKey, Ref } from 'vue'
import type { Segment } from '@/composables/transcriber/useTranscriberApi'
import type { useInlineEdit } from '@/composables/useInlineEdit'

/**
 * The playback position, handed down as one object that never changes. Passed as a number it would render
 * the whole transcript again at every step of the player; this way only what reads `time` follows it.
 */
export interface PlaybackClock {
  time: Ref<number>
}

/** What the rows of one transcript share: at most one of them is being edited, and one being split. */
export interface SegmentEditing {
  edit: ReturnType<typeof useInlineEdit<Segment>>
  /** Segments whose text somebody else changed while it was being edited here. */
  conflicts: Ref<Record<number, boolean>>
  splittingId: Ref<number | null>
}

export const SEGMENT_EDITING: InjectionKey<SegmentEditing> = Symbol('segment-editing')

/** A stretch of a segment's text and when it is spoken. */
export interface TimedPiece {
  text: string
  start: number
  end: number
}

/**
 * The text of a segment cut at its timed words, with the spacing the text itself has; null when the words no
 * longer spell it. The words carry no spaces, and not every language puts one between them.
 */
export function timedPieces(text: string, words: Segment['words']): TimedPiece[] | null {
  const bare = (value: string) => value.replace(/\s+/g, '')
  if (!words?.length || words.map((word) => bare(word.word)).join('') !== bare(text)) return null
  let from = 0
  return words.map(({ word, start, end }) => {
    let to = from
    for (let left = bare(word).length; left > 0; to++) if (!/\s/.test(text[to])) left--
    while (to < text.length && /\s/.test(text[to])) to++
    const piece = text.slice(from, to)
    from = to
    return { text: piece, start, end }
  })
}

/** The longest text the server accepts for one segment. */
export const MAX_SEGMENT_TEXT = 5000
