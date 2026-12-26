<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseButton } from '@autobot/ui'
import { useTranscriberApi, type Segment, type Speaker, type SpeakerSuggestion } from '@/composables/transcriber/useTranscriberApi'
import { createLogger } from '@/utils/debugUtils'

const props = defineProps<{ recordingId: number; speakers: Speaker[]; segments?: Segment[] }>()
const emit = defineEmits<{ (e: 'changed'): void; (e: 'seek', seconds: number): void }>()
const { t } = useI18n()
const api = useTranscriberApi()
const logger = createLogger('SpeakerSuggestions')
const suggestions = ref<SpeakerSuggestion[]>([])
const failed = ref(false)
const loadFailed = ref(false)

let latestLoad = 0
async function load() {
  const turn = ++latestLoad // an older answer would offer again what has just been confirmed
  try {
    const found = (await api.speakerSuggestions(props.recordingId)) ?? []
    if (turn !== latestLoad) return
    suggestions.value = found
    loadFailed.value = false
  } catch (err) {
    if (turn !== latestLoad) return
    loadFailed.value = true
    logger.warn('Failed to load speaker suggestions', err)
  }
}

function label(speakerId: number) {
  return props.speakers.find((s) => s.id === speakerId)?.display_name ?? String(speakerId)
}

async function confirm(suggestion: SpeakerSuggestion) {
  failed.value = false
  try {
    await api.linkSpeaker(suggestion.speaker_id, suggestion.project_speaker_id, true)
    emit('changed')
  } catch (err) {
    failed.value = true
    logger.error('Failed to apply a speaker suggestion', err)
  }
  await load()
}

// A new name, a moved row or a corrected line changes what can be suggested.
watch(
  () => [
    props.speakers.map((s) => `${s.id}:${s.display_name}`).join(),
    (props.segments ?? []).map((s) => `${s.speaker_id}:${s.text}`).join(),
  ].join('|'),
  load,
)
onMounted(load)
</script>

<template>
  <p v-if="failed || loadFailed" role="alert">{{ t('transcriber.suggestions.failed') }}</p>
  <section v-if="suggestions.length" class="speaker-suggestions">
    <h2>{{ t('transcriber.suggestions.title') }}</h2>
    <ul class="list-none p-0">
      <li v-for="item in suggestions" :key="item.speaker_id">
        <p>{{ t('transcriber.suggestions.offer', { speaker: label(item.speaker_id), name: item.name }) }}</p>
        <p v-if="item.shared_with.length">
          {{ t('transcriber.suggestions.shared', { speakers: item.shared_with.map(label).join(', ') }) }}
        </p>
        <ul class="list-none p-0">
          <li v-for="turn in item.turns" :key="turn.segment_id">
            <BaseButton variant="link" size="sm" class="suggestion-turn" @click="emit('seek', turn.start_time)">{{ turn.text }}</BaseButton>
          </li>
        </ul>
        <BaseButton
          variant="outline"
          size="sm"
          class="suggestion-confirm"
          :aria-label="`${t('transcriber.suggestions.confirm')}: ${item.name}`"
          @click="confirm(item)"
        >
          {{ t('transcriber.suggestions.confirm') }}
        </BaseButton>
      </li>
    </ul>
  </section>
</template>
