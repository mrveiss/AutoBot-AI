<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<script setup lang="ts">
import type { Segment, Speaker } from '@/composables/transcriber/useTranscriberApi'
import { useTranscriberApi } from '@/composables/transcriber/useTranscriberApi'
import { nextTick, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import SegmentActions from '@/components/transcriber/SegmentActions.vue'
import { useInlineEdit } from '@/composables/useInlineEdit'
import { useTranscriberStore } from '@/stores/transcriber/useTranscriberStore'

const props = defineProps<{
  segments: Segment[]
  speakers: Speaker[]
  currentTime?: number
  /** Ids in transcript order: joining is offered only between true neighbours, not filtered ones. */
  order?: number[]
}>()
const emit = defineEmits<{
  (e: 'seek', seconds: number): void
  (e: 'reassign', segmentId: number, speakerId: number): void
  (e: 'split', segmentId: number, position: number): void
  (e: 'join', firstId: number, secondId: number): void
}>()

const splittingId = ref<number | null>(null)
const splitBox = ref<HTMLTextAreaElement[]>([])

const invalidSplit = ref(false)

function cancelSplit() {
  splittingId.value = null
  invalidSplit.value = false
}

// Split is two steps: place the cursor in the text, then confirm at that point.
async function onSplit(seg: Segment) {
  if (splittingId.value !== seg.id) {
    splittingId.value = seg.id
    invalidSplit.value = false
    await nextTick()
    splitBox.value[0]?.focus()
    return
  }
  const position = splitBox.value[0]?.selectionStart ?? 0
  // Both halves need text, or there is nothing to split.
  if (!seg.text.slice(0, position).trim() || !seg.text.slice(position).trim()) {
    invalidSplit.value = true
    splitBox.value[0]?.focus()
    return
  }
  cancelSplit()
  emit('split', seg.id, position)
}

function nextId(seg: Segment): number | null {
  const order = props.order ?? props.segments.map((s) => s.id)
  return order[order.indexOf(seg.id) + 1] ?? null
}

const { t } = useI18n()
const api = useTranscriberApi()
const store = useTranscriberStore()
const { editingId, editText, startEdit, saveEdit } = useInlineEdit<Segment>(
  (seg) => seg.text,
  async (seg, value) => {
    await api.updateSegment(seg.id, value)
    store.updateSegmentText(seg.id, value)
  }
)

function fmt(s: number) {
  const m = Math.floor(s / 60), sec = Math.floor(s % 60)
  return `${m}:${sec.toString().padStart(2, '0')}`
}

function speakerName(speakerId: number | null) {
  return store.speakerName(speakerId)
}

// Words are highlighted only while they still spell the segment: a correction drops back to plain text.
function timedWords(seg: Segment) {
  const words = seg.words
  return words && words.map((w) => w.word).join(' ') === seg.text ? words : null
}

function isCurrent(start: number, end: number) {
  const t = props.currentTime ?? 0
  return t >= start && t < end
}

function isActive(seg: Segment) {
  const t = props.currentTime ?? 0
  return t >= seg.start_time && t < seg.end_time
}
</script>

<template>
  <div class="segment-table">
    <div
      v-for="seg in segments"
      :key="seg.id"
      class="segment-row"
      :class="{ 'segment-active': isActive(seg), 'segment-edited': seg.is_edited }"
    >
      <span class="segment-speaker">{{ speakerName(seg.speaker_id) }}</span>
      <button class="segment-time btn-link" @click="emit('seek', seg.start_time)">
        {{ fmt(seg.start_time) }}
      </button>
      <div class="segment-text-cell">
        <span v-if="seg.is_overlap" class="segment-overlap">{{ t('transcriber.overlap') }}</span>
        <textarea
          v-if="splittingId === seg.id"
          ref="splitBox"
          class="segment-split-input"
          rows="2"
          readonly
          :value="seg.text"
          :aria-label="t('transcriber.correct.placeCursor')"
          @keydown.escape="cancelSplit"
        />
        <textarea
          v-else-if="editingId === seg.id"
          v-model="editText"
          class="segment-edit-input"
          rows="2"
          @blur="saveEdit(seg)"
          @keydown.enter.exact.prevent="saveEdit(seg)"
          @keydown.escape="editingId = null"
          autofocus
        />
        <span
          v-else
          class="segment-text"
          @dblclick="startEdit(seg)"
          :title="'Double-click to edit'"
          tabindex="0"
          @keydown.enter="startEdit(seg)"
        >
          <template v-if="timedWords(seg)">
            <span
              v-for="(word, index) in timedWords(seg)"
              :key="index"
              class="segment-word"
              :class="{ 'segment-word-active': isCurrent(word.start, word.end) }"
            >{{ word.word }}{{ ' ' }}</span>
          </template>
          <template v-else>{{ seg.text }}</template>
        </span>
        <template v-if="splittingId === seg.id">
          <p v-if="invalidSplit" class="segment-split-error" role="alert">{{ t('transcriber.correct.invalidPosition') }}</p>
          <button type="button" class="btn btn-sm segment-split-cancel" @click="cancelSplit">
            {{ t('transcriber.correct.cancel') }}
          </button>
        </template>
        <SegmentActions
          :segment="seg"
          :speakers="speakers"
          :can-join="nextId(seg) !== null"
          :splitting="splittingId === seg.id"
          @reassign="(speakerId) => emit('reassign', seg.id, speakerId)"
          @split="onSplit(seg)"
          @join="emit('join', seg.id, nextId(seg)!)"
        />
      </div>
    </div>
  </div>
</template>

<style scoped>
.segment-word-active {
  background: var(--color-primary-light);
  border-radius: 0.2rem;
}

@media (max-width: 640px) {
  .segment-row {
    flex-wrap: wrap;
  }

  .segment-text-cell {
    flex-basis: 100%;
  }
}
</style>
