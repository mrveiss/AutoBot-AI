<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<script setup lang="ts">
import { onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { useSseProgress } from '@/composables/transcriber/useSseProgress'

const props = defineProps<{ recordingId: number }>()
const { t } = useI18n()
const emit = defineEmits<{ (e: 'complete'): void; (e: 'error'): void }>()

const { percent, step, status, connect } = useSseProgress(props.recordingId)

onMounted(() => {
  connect()
})

function onStatusChange() {
  if (status.value === 'complete') emit('complete')
  if (status.value === 'error') emit('error')
}
</script>

<template>
  <div class="processing-progress" @vue:updated="onStatusChange">
    <div class="progress-bar-track">
      <div class="progress-bar-fill" :style="{ width: `${percent}%` }" />
    </div>
    <span class="progress-step">{{ step || t('transcriber.project.status.processing') }} {{ percent }}%</span>
  </div>
</template>
