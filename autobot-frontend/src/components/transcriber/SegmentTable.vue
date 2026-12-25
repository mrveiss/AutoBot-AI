<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<script setup lang="ts">
import { BaseButton, isHttpError } from '@autobot/ui'
import { computed, provide, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import SegmentRow from '@/components/transcriber/SegmentRow.vue'
import { SEGMENT_EDITING, type PlaybackClock } from '@/composables/transcriber/segmentEditing'
import { useTranscriberApi, type Segment, type Speaker } from '@/composables/transcriber/useTranscriberApi'
import { useInlineEdit } from '@/composables/useInlineEdit'
import { useTranscriberStore } from '@/stores/transcriber/useTranscriberStore'

const props = defineProps<{
  segments: Segment[]
  speakers: Speaker[]
  playback?: PlaybackClock
  /** Ids in transcript order: joining is offered only between true neighbours, not filtered ones. */
  order?: number[]
  /** The transcript is about to be replaced: it can be read, not corrected. */
  locked?: boolean
}>()
const emit = defineEmits<{
  (e: 'seek', seconds: number): void
  (e: 'reassign', segmentId: number, speakerId: number): void
  (e: 'split', segmentId: number, position: number, text: string): void
  (e: 'join', firstId: number, secondId: number): void
  (e: 'saved'): void
  /** A speaker was renamed in a row. */
  (e: 'renamed'): void
  /** The server did not take a text because the transcript is no longer the one shown. */
  (e: 'outdated'): void
}>()

const { t } = useI18n()
const api = useTranscriberApi()
const store = useTranscriberStore()
const conflicts = ref<Record<number, boolean>>({})
const splittingId = ref<number | null>(null)

const edit = useInlineEdit<Segment>((seg) => seg.text, saveText)
provide(SEGMENT_EDITING, { edit, conflicts, splittingId })

async function saveText(seg: Segment, value: string, base: string) {
  delete conflicts.value[seg.id]
  try {
    await api.updateSegment(seg.id, value, base)
  } catch (err) {
    // 404: joined into another segment, or a new run has replaced it.
    if (isHttpError(err) && (err.status === 409 || err.status === 404)) {
      if (err.code === 'changed') {
        conflicts.value[seg.id] = true
        edit.rebase(seg.id)
      }
      emit('outdated')
    }
    throw err
  }
  store.updateSegmentText(seg.id, value)
  emit('saved')
}

const orderIds = computed(() => props.order ?? props.segments.map((s) => s.id))

/** The segment each row can be joined with: the next one, and only while it is the next row shown too. */
const joinable = computed(() => {
  const following = new Map(orderIds.value.map((id, index) => [id, orderIds.value[index + 1]]))
  const partners = new Map<number, number>()
  props.segments.forEach((seg, index) => {
    const next = props.segments[index + 1]?.id
    if (next !== undefined && following.get(seg.id) === next) partners.set(seg.id, next)
  })
  return partners
})

// The player moves many times a second; the rows are looked at again only when another segment is playing.
const bounds = computed(() => props.segments.map((s) => [s.id, s.start_time, s.end_time] as const))
const activeKey = computed(() => {
  const time = props.playback?.time.value ?? 0
  return bounds.value.filter(([, start, end]) => time >= start && time < end).map(([id]) => id).join()
})
const activeIds = computed(() => new Set(activeKey.value.split(',').map(Number)))

// Typed text whose segment is gone, after a join elsewhere or a new run: shown here, so that it can be copied.
const orphans = computed(() => {
  const present = new Set(orderIds.value)
  return edit.drafts.value.filter((draft) => !present.has(draft.id))
})
watch(orderIds, (ids) => {
  if (edit.editingId.value !== null && !ids.includes(edit.editingId.value)) edit.setAside()
  if (splittingId.value !== null && !ids.includes(splittingId.value)) splittingId.value = null
})

const onSeek = (seconds: number) => emit('seek', seconds)
const onReassign = (id: number, speakerId: number) => emit('reassign', id, speakerId)
const onSplit = (id: number, position: number, text: string) => emit('split', id, position, text)
const onJoin = (first: number, second: number) => emit('join', first, second)

defineExpose({ drafts: edit.drafts, settle: edit.settle, discardAll: edit.discardAll })
</script>

<template>
  <div class="segment-table">
    <div v-if="orphans.length" class="segment-orphans text-autobot-error" role="alert">
      <p>{{ t('transcriber.unsaved.gone') }}</p>
      <ul>
        <li v-for="draft in orphans" :key="draft.id">
          <q>{{ draft.text }}</q>
          <BaseButton variant="outline" size="sm" class="draft-discard" @click="edit.discard(draft.id)">{{ t('transcriber.unsaved.discard') }}</BaseButton>
        </li>
      </ul>
    </div>
    <SegmentRow
      v-for="seg in segments"
      :key="seg.id"
      :segment="seg"
      :speakers="speakers"
      :active="activeIds.has(seg.id)"
      :partner="joinable.get(seg.id)"
      :locked="locked"
      :playback="playback"
      @seek="onSeek"
      @reassign="onReassign"
      @split="onSplit"
      @join="onJoin"
      @renamed="emit('renamed')"
    />
  </div>
</template>
