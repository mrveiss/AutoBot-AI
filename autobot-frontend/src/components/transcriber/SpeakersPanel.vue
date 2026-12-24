<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useNameDrafts } from '@/composables/transcriber/useNameDrafts'
import { useTranscriberApi, type ProjectSpeaker, type Speaker } from '@/composables/transcriber/useTranscriberApi'
import { createLogger } from '@/utils/debugUtils'

const props = defineProps<{ projectId: number; speakers: Speaker[] }>()
const emit = defineEmits<{ (e: 'changed'): void }>()
const { t } = useI18n()
const api = useTranscriberApi()
const logger = createLogger('SpeakersPanel')

const people = ref<ProjectSpeaker[]>([])
const error = ref('')
const { shownName, typeName, commitName } = useNameDrafts()

async function loadPeople() {
  try {
    people.value = (await api.listProjectSpeakers(props.projectId)) ?? []
  } catch (err) {
    logger.warn('Failed to load project speakers', err)
  }
}

async function change(action: () => Promise<unknown>): Promise<boolean> {
  error.value = ''
  try {
    await action()
    emit('changed')
    await loadPeople()
    return true
  } catch (err) {
    logger.error('Speaker change failed', err)
    error.value = t('transcriber.people.failed')
    return false
  }
}

function rename(speaker: Speaker, event: Event) {
  return commitName(speaker.id, speaker.display_name, event, (name) => change(() => api.updateSpeaker(speaker.id, name)))
}

function link(speaker: Speaker, event: Event) {
  const select = event.target as HTMLSelectElement
  const value = select.value
  select.value = String(speaker.project_speaker_id ?? '') // the saved link, until the new one is saved too
  change(() => api.linkSpeaker(speaker.id, value ? Number(value) : null))
}

onMounted(loadPeople)
</script>

<template>
  <section class="speakers-panel">
    <h2>{{ t('transcriber.people.speakers') }}</h2>
    <ul>
      <li v-for="speaker in speakers" :key="speaker.id">
        <input
          :value="shownName(speaker.id, speaker.display_name)"
          maxlength="100"
          :aria-label="`${t('transcriber.people.name')}: ${speaker.display_name}`"
          @input="typeName(speaker.id, $event)"
          @change="rename(speaker, $event)"
        />
        <select
          :value="speaker.project_speaker_id ?? ''"
          :aria-label="`${t('transcriber.people.link')}: ${speaker.display_name}`"
          @change="link(speaker, $event)"
        >
          <option value="">{{ t('transcriber.people.notLinked') }}</option>
          <option v-for="person in people" :key="person.id" :value="person.id">{{ person.name }}</option>
        </select>
      </li>
    </ul>
    <p v-if="error" role="alert">{{ error }}</p>
  </section>
</template>

<style scoped>
.speakers-panel ul {
  list-style: none;
  padding: 0;
}

.speakers-panel li {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  margin-bottom: 0.25rem;
}
</style>
