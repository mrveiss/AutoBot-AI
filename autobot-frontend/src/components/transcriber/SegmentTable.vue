<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<script setup lang="ts">
import type { Segment, Speaker } from '@/composables/transcriber/useTranscriberApi'
import { useTranscriberApi } from '@/composables/transcriber/useTranscriberApi'
import { computed, nextTick, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import SegmentActions from '@/components/transcriber/SegmentActions.vue'
import SegmentWords from '@/components/transcriber/SegmentWords.vue'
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
  (e: 'saved'): void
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
  // The server counts characters, the browser UTF-16 units.
  emit('split', seg.id, Array.from(seg.text.slice(0, position)).length)
}

/** The segment each row can be joined with: the next one, and only while it is the next row shown too. */
const joinable = computed(() => {
  const order = props.order ?? props.segments.map((s) => s.id)
  const following = new Map(order.map((id, index) => [id, order[index + 1]]))
  const partners = new Map<number, number>()
  props.segments.forEach((seg, index) => {
    const next = props.segments[index + 1]?.id
    if (next !== undefined && following.get(seg.id) === next) partners.set(seg.id, next)
  })
  return partners
})

const { t } = useI18n()
const api = useTranscriberApi()
const store = useTranscriberStore()
const { editingId, editText, unsaved, startEdit, cancelEdit, saveEdit } = useInlineEdit<Segment>(
  (seg) => seg.text,
  async (seg, value) => {
    await api.updateSegment(seg.id, value)
    store.updateSegmentText(seg.id, value)
    emit('saved')
  }
)

const table = ref<HTMLElement | null>(null)
const editBox = ref<HTMLTextAreaElement[]>([])

async function openEditor(seg: Segment) {
  startEdit(seg)
  await nextTick()
  editBox.value[0]?.focus()
}

// Closing with a key puts the focus back on the text instead of dropping it to the page.
async function focusText(id: number) {
  await nextTick()
  table.value?.querySelector<HTMLElement>(`[data-segment-text="${id}"]`)?.focus()
}

async function saveByKey(seg: Segment) {
  await saveEdit(seg)
  // Moved on while the save was under way: leave the focus where it is now.
  const focused = document.activeElement
  if (focused && focused !== document.body && !focused.classList.contains('segment-edit-input')) return
  if (editingId.value === null) await focusText(seg.id)
}

function cancelByKey(seg: Segment) {
  cancelEdit()
  return focusText(seg.id)
}

function cancelSplitOf(seg: Segment) {
  cancelSplit()
  return focusText(seg.id)
}

// A screen reader activates a button with a click that has no pointer behind it; one mouse click does not edit.
function onTextClick(event: MouseEvent, seg: Segment) {
  if (event.detail === 0) void openEditor(seg)
}

function fmt(s: number) {
  const m = Math.floor(s / 60), sec = Math.floor(s % 60)
  return `${m}:${sec.toString().padStart(2, '0')}`
}

function speakerName(speakerId: number | null) {
  return store.speakerName(speakerId)
}

// Words are highlighted only while they still spell the segment: a correction drops back to plain text.
const timedWords = computed(
  () =>
    new Map(
      props.segments.flatMap((seg) =>
        seg.words && seg.words.map((w) => w.word).join(' ') === seg.text ? [[seg.id, seg.words] as const] : [],
      ),
    ),
)

function isActive(seg: Segment) {
  const t = props.currentTime ?? 0
  return t >= seg.start_time && t < seg.end_time
}
</script>

<template>
  <div ref="table" class="segment-table">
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
          @keydown.escape="cancelSplitOf(seg)"
        />
        <textarea
          v-else-if="editingId === seg.id"
          ref="editBox"
          v-model="editText"
          :aria-label="t('transcriber.correct.text')"
          class="segment-edit-input"
          rows="2"
          @blur="saveEdit(seg)"
          @keydown.enter.exact.prevent="saveByKey(seg)"
          @keydown.escape="cancelByKey(seg)"
        />
        <span
          v-else
          class="segment-text"
          :data-segment-text="seg.id"
          role="button"
          tabindex="0"
          :title="t('transcriber.correct.edit')"
          @dblclick="openEditor(seg)"
          @click="onTextClick($event, seg)"
          @keydown.enter.prevent="openEditor(seg)"
          @keydown.space.prevent="openEditor(seg)"
        >
          <SegmentWords
            v-if="timedWords.has(seg.id)"
            :words="timedWords.get(seg.id)!"
            :time="isActive(seg) ? (currentTime ?? 0) : null"
          />
          <template v-else>{{ seg.text }}</template>
        </span>
        <p v-if="unsaved[seg.id] !== undefined" class="segment-unsaved" role="alert">
          {{ t('transcriber.correct.notSaved') }}
        </p>
        <template v-if="splittingId === seg.id">
          <p v-if="invalidSplit" class="segment-split-error" role="alert">{{ t('transcriber.correct.invalidPosition') }}</p>
          <button type="button" class="btn btn-sm segment-split-cancel" @click="cancelSplitOf(seg)">
            {{ t('transcriber.correct.cancel') }}
          </button>
        </template>
        <SegmentActions
          :segment="seg"
          :speakers="speakers"
          :can-join="joinable.has(seg.id)"
          :splitting="splittingId === seg.id"
          @reassign="(speakerId) => emit('reassign', seg.id, speakerId)"
          @split="onSplit(seg)"
          @join="emit('join', seg.id, joinable.get(seg.id)!)"
        />
      </div>
    </div>
  </div>
</template>

<style scoped>
.segment-unsaved {
  color: var(--color-danger);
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
