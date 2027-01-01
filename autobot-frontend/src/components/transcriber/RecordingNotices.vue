<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import SpeechModelHint from '@/components/speech/SpeechModelHint.vue'
import type { Recording } from '@/composables/transcriber/useTranscriberApi'

const props = defineProps<{ recording: Recording }>()
const { t, te } = useI18n()

const clock = (seconds: number) =>
  `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`

/** Without the English check, a text not translated yet would be replaced by another reason (#22302). */
const hasText = (key: string) => te(key) || te(key, 'en')

/** One line per reason, naming the turns it covers (#24187). */
function unrecognised(turns: [number, number, string][]): string[] {
  const spans = new Map<string, string[]>()
  for (const [start, end, code] of turns) {
    spans.set(code, [...(spans.get(code) ?? []), `${clock(start)}-${clock(end)}`])
  }
  return [...spans].map(([code, list]) => {
    const key = `transcriber.notices.unrecognisedReason.${code}`
    const reason = t(hasText(key) ? key : 'transcriber.notices.unrecognisedReason.engine_failed')
    return t('transcriber.notices.unrecognisedTurns', { turns: list.join(', '), reason })
  })
}

const notices = computed(() => {
  const list: string[] = []
  const { separation_status: status, separation_reason: reason } = props.recording
  if (status === 'unavailable' || status === 'failed') {
    const key = `transcriber.notices.separationReason.${reason}`
    list.push(t(`transcriber.notices.separation.${status}`))
    list.push(t(hasText(key) ? key : 'transcriber.notices.separationReason.error'))
  }
  const parts = props.recording.separation_windows ?? 1
  if (parts > 1) list.push(t('transcriber.notices.separatedInWindows', { parts }))
  const requested = props.recording.separation_requested_speakers
  if (requested) list.push(t('transcriber.notices.fewerSpeakersThanRequested', { requested }))
  const { failed_turns: failed, noise_turns: noise } = props.recording
  if (failed) list.push(t('transcriber.notices.failedTurns', { count: failed }))
  if (noise) list.push(t('transcriber.notices.noiseTurns', { count: noise }))
  list.push(...unrecognised(props.recording.unrecognised_turns ?? []))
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
    <li v-if="recording.speech_model_note === 'language_model_not_installed'"><SpeechModelHint missing /></li>
  </ul>
</template>
