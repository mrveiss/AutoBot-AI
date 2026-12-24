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

/** The longest text the server accepts for one segment. */
export const MAX_SEGMENT_TEXT = 5000
