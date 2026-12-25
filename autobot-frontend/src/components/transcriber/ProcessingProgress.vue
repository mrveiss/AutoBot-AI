<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025-2026 mrveiss -->
<script setup lang="ts">
import { BaseSpinner } from '@autobot/ui'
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

const { step, live, connect } = useSseProgress(props.recordingId, () => emit('changed'))
watch(live, (on) => emit('live', on))
onMounted(connect)
// Gone, it delivers nothing: the parent must poll again.
onBeforeUnmount(() => emit('live', false))

// The server knows no percentage, only the state the run is in.
const label = computed(() =>
  t(`transcriber.project.status.${step.value === 'pending' ? 'pending' : 'processing'}`),
)
</script>

<template>
  <div class="processing-progress flex items-center gap-2 text-sm text-autobot-text-secondary" role="status">
    <BaseSpinner size="sm" />
    <span class="progress-step">{{ label }}</span>
  </div>
</template>
