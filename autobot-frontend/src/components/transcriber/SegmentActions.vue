<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import CommitSelect from '@/components/transcriber/CommitSelect.vue'
import type { Segment, Speaker } from '@/composables/transcriber/useTranscriberApi'

defineProps<{
  segment: Segment
  speakers: Speaker[]
  canJoin: boolean
  splitting: boolean
  /** Typed text of this segment, or of the one it would be joined with, is not saved yet. */
  hasDraft?: boolean
}>()
const emit = defineEmits<{
  (e: 'reassign', speakerId: number): void
  (e: 'split'): void
  (e: 'join'): void
}>()
const { t } = useI18n()

const hint = (blocked?: boolean) => (blocked ? t('transcriber.correct.saveFirst') : undefined)
</script>

<template>
  <div class="segment-actions">
    <CommitSelect
      :value="String(segment.speaker_id ?? '')"
      :aria-label="t('transcriber.correct.speaker')"
      @commit="(speakerId) => emit('reassign', Number(speakerId))"
    >
      <option v-for="speaker in speakers" :key="speaker.id" :value="speaker.id">{{ speaker.display_name }}</option>
    </CommitSelect>
    <button type="button" class="btn btn-sm segment-split" :disabled="hasDraft" :title="hint(hasDraft)" @click="emit('split')">
      {{ t(splitting ? 'transcriber.correct.splitHere' : 'transcriber.correct.split') }}
    </button>
    <button
      v-if="canJoin"
      type="button"
      class="btn btn-sm segment-join"
      :disabled="hasDraft"
      :title="hint(hasDraft)"
      @click="emit('join')"
    >
      {{ t('transcriber.correct.join') }}
    </button>
  </div>
</template>

<style scoped>
.segment-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}
</style>
