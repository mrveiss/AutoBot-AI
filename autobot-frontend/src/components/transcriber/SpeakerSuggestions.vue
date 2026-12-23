<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useTranscriberApi, type Speaker, type SpeakerSuggestion } from '@/composables/transcriber/useTranscriberApi'
import { createLogger } from '@/utils/debugUtils'

const props = defineProps<{ recordingId: number; speakers: Speaker[] }>()
const emit = defineEmits<{ (e: 'changed'): void; (e: 'seek', seconds: number): void }>()
const { t } = useI18n()
const api = useTranscriberApi()
const logger = createLogger('SpeakerSuggestions')
const suggestions = ref<SpeakerSuggestion[]>([])

async function load() {
  try {
    suggestions.value = (await api.speakerSuggestions(props.recordingId)) ?? []
  } catch (err) {
    logger.warn('Failed to load speaker suggestions', err)
  }
}

function label(speakerId: number) {
  return props.speakers.find((s) => s.id === speakerId)?.display_name ?? String(speakerId)
}

async function confirm(suggestion: SpeakerSuggestion) {
  try {
    await api.linkSpeaker(suggestion.speaker_id, suggestion.project_speaker_id, true)
    emit('changed')
  } catch (err) {
    logger.error('Failed to apply a speaker suggestion', err)
  }
  await load()
}

onMounted(load)
</script>

<template>
  <section v-if="suggestions.length" class="speaker-suggestions">
    <h2>{{ t('transcriber.suggestions.title') }}</h2>
    <ul>
      <li v-for="item in suggestions" :key="item.speaker_id">
        <p>{{ t('transcriber.suggestions.offer', { speaker: label(item.speaker_id), name: item.name }) }}</p>
        <p v-if="item.shared_with.length">
          {{ t('transcriber.suggestions.shared', { speakers: item.shared_with.map(label).join(', ') }) }}
        </p>
        <ul>
          <li v-for="turn in item.turns" :key="turn.segment_id">
            <button type="button" class="btn-link" @click="emit('seek', turn.start_time)">{{ turn.text }}</button>
          </li>
        </ul>
        <button type="button" class="btn btn-sm suggestion-confirm" @click="confirm(item)">
          {{ t('transcriber.suggestions.confirm') }}
        </button>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.speaker-suggestions ul {
  list-style: none;
  padding: 0;
}
</style>
