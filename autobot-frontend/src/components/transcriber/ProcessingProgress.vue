<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025-2026 mrveiss -->
<script setup lang="ts">
import { BaseProgress, BaseSpinner } from '@autobot/ui'
import { computed, onBeforeUnmount, onMounted, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useSseProgress } from '@/composables/transcriber/useSseProgress'

const props = defineProps<{ recordingId: number }>()
const emit = defineEmits<{
  /** The server reported the run's state: read the recording again. */
  (e: 'changed'): void
  /** Whether events are arriving; while they are not, the parent polls. */
  (e: 'live', live: boolean): void
}>()
const { t } = useI18n()

const { step, stage, percent, live, connect } = useSseProgress(props.recordingId, () => emit('changed'))
watch(live, (on) => emit('live', on))
onMounted(connect)
// Gone, it delivers nothing: the parent must poll again.
onBeforeUnmount(() => emit('live', false))

const STAGES = ['reading', 'separating', 'transcribing', 'saving']
// Stage and number come from the stream alone: once it is not live they are old news.
const label = computed(() =>
  live.value && STAGES.includes(stage.value)
    ? t(`transcriber.project.progress.stage.${stage.value}`)
    : t(`transcriber.project.status.${step.value === 'pending' ? 'pending' : 'processing'}`),
)
const share = computed(() => (live.value && step.value === 'processing' ? percent.value : null))
</script>

<template>
  <div class="processing-progress flex items-center gap-2 text-sm text-autobot-text-secondary">
    <BaseProgress
      v-if="share !== null"
      class="max-w-40"
      size="sm"
      :value="share"
      :label="t('transcriber.project.progress.label')"
    />
    <!-- No number: a progress bar without a value is an indeterminate one. -->
    <span v-else class="flex" role="progressbar" :aria-label="t('transcriber.project.progress.label')">
      <BaseSpinner size="sm" />
    </span>
    <span class="progress-step" role="status">{{ label }}</span>
    <span v-if="share !== null" class="progress-percent">
      {{ t('transcriber.project.progress.percent', { percent: share }) }}
    </span>
  </div>
</template>
