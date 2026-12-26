<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<script setup lang="ts">
import { BaseButton } from '@autobot/ui'
import { computed, inject, nextTick, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import SegmentActions from '@/components/transcriber/SegmentActions.vue'
import SegmentWords from '@/components/transcriber/SegmentWords.vue'
import SpeakerLabel from '@/components/transcriber/SpeakerLabel.vue'
import {
  MAX_SEGMENT_TEXT,
  SEGMENT_EDITING,
  timedPieces,
  type PlaybackClock,
} from '@/composables/transcriber/segmentEditing'
import type { Segment, Speaker } from '@/composables/transcriber/useTranscriberApi'
import { useTranscriberStore } from '@/stores/transcriber/useTranscriberStore'

const props = defineProps<{
  segment: Segment
  speakers: Speaker[]
  active: boolean
  /** The segment this one can be joined with. */
  partner?: number
  locked?: boolean
  playback?: PlaybackClock
}>()
const emit = defineEmits<{
  (e: 'seek', seconds: number): void
  (e: 'reassign', segmentId: number, speakerId: number): void
  (e: 'split', segmentId: number, position: number, text: string): void
  (e: 'join', firstId: number, secondId: number): void
  (e: 'renamed'): void
}>()

const { t } = useI18n()
const store = useTranscriberStore()
const { edit, conflicts, splittingId } = inject(SEGMENT_EDITING)!
const { editingId, editText, unsaved, draftIds } = edit

const isEditing = computed(() => editingId.value === props.segment.id)
const isSplitting = computed(() => splittingId.value === props.segment.id)
const notSaved = computed(() => unsaved.value[props.segment.id] !== undefined)
const conflict = computed(() => notSaved.value && conflicts.value[props.segment.id] === true)
// Splitting or joining works on the saved text, so typed text has to be saved first.
const hasDraft = computed(
  () => draftIds.value.has(props.segment.id) || (props.partner !== undefined && draftIds.value.has(props.partner)),
)
const speakerName = computed(() => store.speakerName(props.segment.speaker_id))
const speaker = computed(() => props.speakers.find((s) => s.id === props.segment.speaker_id))
// Words are highlighted only while they still spell the segment: a correction drops back to plain text.
const timedWords = computed(() => timedPieces(props.segment.text, props.segment.words))

const editBox = ref<HTMLTextAreaElement | null>(null)
const splitBox = ref<HTMLTextAreaElement | null>(null)
const textSpan = ref<HTMLElement | null>(null)
const invalidSplit = ref(false)

async function openEditor() {
  if (props.locked) return
  edit.startEdit(props.segment)
  await nextTick()
  editBox.value?.focus()
}

// Closing with a key puts the focus back on the text instead of dropping it to the page.
async function focusText() {
  await nextTick()
  textSpan.value?.focus()
}

async function saveByKey() {
  if (props.locked) return
  await edit.saveEdit(props.segment)
  // Moved on while the save was under way: leave the focus where it is now.
  const focused = document.activeElement
  if (focused && focused !== document.body && !focused.classList.contains('segment-edit-input')) return
  if (editingId.value === null) await focusText()
}

function cancelByKey() {
  edit.cancelEdit()
  return focusText()
}

// Writing over somebody else's change takes a deliberate Enter, and a locked transcript takes no text at all:
// leaving the editor then only keeps what was typed.
function onEditorBlur() {
  if (!isEditing.value) return
  if (conflict.value || props.locked) edit.setAside()
  else void edit.saveEdit(props.segment)
}

// A screen reader activates a button with a click that has no pointer behind it; one mouse click does not edit.
function onTextClick(event: MouseEvent) {
  if (event.detail === 0) void openEditor()
}

function cancelSplit() {
  splittingId.value = null
  invalidSplit.value = false
  return focusText()
}

// Split is two steps: place the cursor in the text, then confirm at that point.
async function onSplit() {
  if (!isSplitting.value) {
    splittingId.value = props.segment.id
    invalidSplit.value = false
    await nextTick()
    splitBox.value?.focus()
    return
  }
  const { id, text } = props.segment
  const position = splitBox.value?.selectionStart ?? 0
  // Both halves need text, or there is nothing to split.
  if (!text.slice(0, position).trim() || !text.slice(position).trim()) {
    invalidSplit.value = true
    splitBox.value?.focus()
    return
  }
  splittingId.value = null
  invalidSplit.value = false
  // The server counts characters, the browser UTF-16 units.
  emit('split', id, Array.from(text.slice(0, position)).length, text)
}

function fmt(s: number) {
  const m = Math.floor(s / 60), sec = Math.floor(s % 60)
  return `${m}:${sec.toString().padStart(2, '0')}`
}
</script>

<template>
  <div
    class="segment-row flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-autobot-border px-2 py-3"
    :class="{
      'segment-active bg-autobot-bg-tertiary shadow-[inset_3px_0_0_var(--color-primary)]': active,
      'segment-edited': segment.is_edited,
    }"
  >
    <span class="segment-speaker">
      <SpeakerLabel :speaker="speaker" :name="speakerName" :locked="locked" @renamed="emit('renamed')" />
    </span>
    <BaseButton variant="link" size="sm" class="segment-time" @click="emit('seek', segment.start_time)">
      <span class="font-mono">{{ fmt(segment.start_time) }}</span>
    </BaseButton>
    <!-- On its own line below speaker and time on a narrow screen (#23668). -->
    <div class="segment-text-cell min-w-0 basis-full break-words sm:basis-0 sm:flex-1">
      <span v-if="segment.is_overlap" class="segment-overlap">{{ t('transcriber.overlap') }}</span>
      <textarea
        v-if="isSplitting"
        ref="splitBox"
        class="segment-split-input w-full"
        rows="2"
        readonly
        :value="segment.text"
        :aria-label="t('transcriber.correct.placeCursor')"
        @keydown.escape="cancelSplit"
      />
      <textarea
        v-else-if="isEditing"
        ref="editBox"
        v-model="editText"
        :aria-label="t('transcriber.correct.text')"
        :maxlength="MAX_SEGMENT_TEXT"
        :readonly="locked"
        class="segment-edit-input w-full"
        rows="2"
        @blur="onEditorBlur"
        @keydown.enter.exact.prevent="saveByKey"
        @keydown.escape="cancelByKey"
      />
      <span
        v-else
        ref="textSpan"
        class="segment-text"
        :data-segment-text="segment.id"
        :role="locked ? undefined : 'button'"
        :tabindex="locked ? undefined : 0"
        :title="locked ? undefined : t('transcriber.correct.edit')"
        @dblclick="openEditor"
        @click="onTextClick"
        @keydown.enter.prevent="openEditor"
        @keydown.space.prevent="openEditor"
      >
        <SegmentWords v-if="timedWords" :words="timedWords" :active="active" :playback="playback" />
        <template v-else>{{ segment.text }}</template>
      </span>
      <p v-if="notSaved" class="segment-unsaved text-autobot-error" role="alert">
        <template v-if="conflict">{{ t('transcriber.correct.conflict') }} <q>{{ segment.text }}</q></template>
        <template v-else>{{ t('transcriber.correct.notSaved') }}</template>
      </p>
      <template v-if="isSplitting">
        <p v-if="invalidSplit" class="segment-split-error" role="alert">{{ t('transcriber.correct.invalidPosition') }}</p>
        <BaseButton variant="outline" size="sm" class="segment-split-cancel" @click="cancelSplit">
          {{ t('transcriber.correct.cancel') }}
        </BaseButton>
      </template>
      <SegmentActions
        v-if="!locked"
        :segment="segment"
        :speakers="speakers"
        :can-join="partner !== undefined"
        :splitting="isSplitting"
        :has-draft="hasDraft"
        @reassign="(speakerId) => emit('reassign', segment.id, speakerId)"
        @split="onSplit"
        @join="partner !== undefined && emit('join', segment.id, partner)"
      />
    </div>
  </div>
</template>
