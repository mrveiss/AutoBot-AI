<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useNameDrafts } from '@/composables/transcriber/useNameDrafts'
import { useTranscriberApi, type ProjectSpeaker } from '@/composables/transcriber/useTranscriberApi'
import { createLogger } from '@/utils/debugUtils'

const props = defineProps<{ projectId: number; revision?: number }>()
const { t } = useI18n()
const api = useTranscriberApi()
const logger = createLogger('ProjectSpeakers')

const people = ref<ProjectSpeaker[]>([])
const list = ref('')
const error = ref('')
const { shownName, typeName, commitName } = useNameDrafts()

async function attempt(action: () => Promise<unknown>): Promise<boolean> {
  error.value = ''
  try {
    await action()
    people.value = (await api.listProjectSpeakers(props.projectId)) ?? []
    return true
  } catch (err) {
    logger.error('Project speaker request failed', err)
    error.value = t('transcriber.people.failed')
    return false
  }
}

const load = () => attempt(async () => undefined)

function add() {
  const names = list.value.split('\n').map((n) => n.trim()).filter(Boolean)
  if (!names.length) return
  attempt(async () => {
    await api.addProjectSpeakers(props.projectId, names)
    list.value = ''
  })
}

function rename(person: ProjectSpeaker, event: Event) {
  return commitName(person.id, person.name, event, (name) => attempt(() => api.renameProjectSpeaker(person.id, name)))
}

// Removing a person unlinks them from every recording, and nothing brings the links back.
function remove(person: ProjectSpeaker) {
  if (!window.confirm(t('transcriber.people.confirmRemove', { name: person.name }))) return
  return attempt(() => api.removeProjectSpeaker(person.id))
}

watch(() => [props.projectId, props.revision], load)
onMounted(load)
</script>

<template>
  <section class="project-speakers">
    <h2>{{ t('transcriber.people.title') }}</h2>
    <ul>
      <li v-for="person in people" :key="person.id">
        <input
          :value="shownName(person.id, person.name)"
          maxlength="100"
          :aria-label="`${t('transcriber.people.name')}: ${person.name}`"
          @input="typeName(person.id, $event)"
          @change="rename(person, $event)"
        />
        <button
          type="button"
          class="btn btn-sm remove-person"
          :aria-label="`${t('transcriber.people.remove')}: ${person.name}`"
          @click="remove(person)"
        >
          {{ t('transcriber.people.remove') }}
        </button>
      </li>
    </ul>
    <label>
      {{ t('transcriber.people.addList') }}
      <textarea v-model="list" rows="3" />
    </label>
    <button type="button" class="btn btn-sm" :disabled="!list.trim()" @click="add">
      {{ t('transcriber.people.add') }}
    </button>
    <p v-if="error" role="alert">{{ error }}</p>
  </section>
</template>

<style scoped>
.project-speakers {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  align-items: flex-start;
}

.project-speakers ul {
  list-style: none;
  padding: 0;
}

.project-speakers li {
  display: flex;
  gap: 0.5rem;
  margin-bottom: 0.25rem;
}
</style>
