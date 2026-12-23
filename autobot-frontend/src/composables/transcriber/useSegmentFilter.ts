// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { computed, ref, type Ref } from 'vue'
import type { Segment } from '@/composables/transcriber/useTranscriberApi'

/** Search text and speaker filter over a transcript (#23667). */
export function useSegmentFilter(segments: Ref<Segment[]>) {
  const query = ref('')
  const speakerId = ref<number | null>(null)
  const filtered = computed(() => {
    const needle = query.value.trim().toLocaleLowerCase()
    return segments.value.filter(
      (segment) =>
        (speakerId.value === null || segment.speaker_id === speakerId.value) &&
        (!needle || segment.text.toLocaleLowerCase().includes(needle)),
    )
  })
  return { query, speakerId, filtered }
}
