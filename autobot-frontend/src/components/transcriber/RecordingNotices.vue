<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { Recording } from '@/composables/transcriber/useTranscriberApi'

const props = defineProps<{ recording: Recording }>()
const { t, te } = useI18n()

const notices = computed(() => {
  const list: string[] = []
  const { separation_status: status, separation_reason: reason } = props.recording
  if (status === 'unavailable' || status === 'failed') {
    const key = `transcriber.notices.separationReason.${reason}`
    list.push(t(`transcriber.notices.separation.${status}`))
    list.push(t(te(key) ? key : 'transcriber.notices.separationReason.error'))
  }
  const { failed_turns: failed, noise_turns: noise } = props.recording
  if (failed) list.push(t('transcriber.notices.failedTurns', { count: failed }))
  if (noise) list.push(t('transcriber.notices.noiseTurns', { count: noise }))
  const { speech_model_note: note, speech_model: model } = props.recording
  if (note) {
    const key = note === 'language_model_not_installed' ? 'languageModelNotInstalled' : 'smallerModel'
    list.push(t(`transcriber.notices.${key}`, { model }))
  }
  return list
})
</script>

<template>
  <ul
    v-if="notices.length"
    class="recording-notices m-0 list-none rounded-lg border border-autobot-warning px-4 py-3 text-autobot-text-primary"
    role="status"
  >
    <li v-for="notice in notices" :key="notice">{{ notice }}</li>
  </ul>
</template>
