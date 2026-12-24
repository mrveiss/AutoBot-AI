<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import type { Segment, Speaker } from '@/composables/transcriber/useTranscriberApi'

const props = defineProps<{ segment: Segment; speakers: Speaker[]; canJoin: boolean; splitting: boolean }>()
const emit = defineEmits<{
  (e: 'reassign', speakerId: number): void
  (e: 'split'): void
  (e: 'join'): void
}>()
const { t } = useI18n()

function onReassign(event: Event) {
  const select = event.target as HTMLSelectElement
  const speakerId = Number(select.value)
  select.value = String(props.segment.speaker_id) // the saved speaker, until the new one is saved too
  emit('reassign', speakerId)
}
</script>

<template>
  <div class="segment-actions">
    <select :value="segment.speaker_id" :aria-label="t('transcriber.correct.speaker')" @change="onReassign">
      <option v-for="speaker in speakers" :key="speaker.id" :value="speaker.id">{{ speaker.display_name }}</option>
    </select>
    <button type="button" class="btn btn-sm segment-split" @click="emit('split')">
      {{ t(splitting ? 'transcriber.correct.splitHere' : 'transcriber.correct.split') }}
    </button>
    <button v-if="canJoin" type="button" class="btn btn-sm segment-join" @click="emit('join')">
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
