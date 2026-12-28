<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  BoardCreateModal — makes a board and hands it to the view (#12213, #12695). A Kanban board belongs
  to a project, a sprint board to one of the project's sprints, so `kind` decides whether the form asks
  for a sprint as well. The server returns the existing board when there already is one.
-->
<template>
  <BaseModal
    :model-value="true"
    :close-label="t('ui.modal.closeDialog')"
    :title="kind === 'sprint' ? t('llc.boards.createSprintTitle') : t('llc.boards.createTitle')"
    size="sm"
    :locked="creating"
    @close="emit('close')"
  >
    <form class="flex flex-col gap-4" @submit.prevent="submit">
      <BaseFormField :label="t('llc.boards.project')">
        <template #default="{ id }">
          <select :id="id" v-model="projectId" :class="CONTROL_CLASS" :disabled="projects.state !== 'ready'" data-testid="board-project">
            <option value="" disabled>{{ projects.state === 'loading' ? t('llc.boards.loadingProjects') : t('llc.boards.selectProject') }}</option>
            <option v-for="p in projects.items" :key="p.id" :value="p.id">{{ p.name }}</option>
          </select>
        </template>
      </BaseFormField>
      <p v-if="projects.state === 'ready' && !projects.items.length" :class="HINT_CLASS">{{ t('llc.boards.noProjects') }}</p>

      <template v-if="kind === 'sprint' && projectId">
        <BaseFormField :label="t('llc.boards.sprint')">
          <template #default="{ id }">
            <select :id="id" v-model="sprintId" :class="CONTROL_CLASS" :disabled="sprints.state !== 'ready'" data-testid="board-sprint">
              <option value="" disabled>{{ sprints.state === 'loading' ? t('llc.boards.loadingSprints') : t('llc.boards.selectSprint') }}</option>
              <option v-for="s in sprints.items" :key="s.id" :value="s.id">{{ s.name }}</option>
            </select>
          </template>
        </BaseFormField>
        <p v-if="sprints.state === 'ready' && !sprints.items.length" :class="HINT_CLASS">{{ t('llc.boards.noSprints') }}</p>
      </template>

      <BaseAlert v-if="failedList" variant="error" :message="t(failedList.messageKey)" data-testid="board-list-failed">
        <template #actions>
          <BaseButton variant="secondary" size="sm" @click="failedList.retry()">{{ t('common.retry') }}</BaseButton>
        </template>
      </BaseAlert>
      <BaseAlert v-if="createError" variant="error" :message="createError" data-testid="board-create-failed" />
    </form>

    <template #actions>
      <BaseButton variant="secondary" :disabled="creating" @click="emit('close')">{{ t('common.cancel') }}</BaseButton>
      <BaseButton variant="primary" :disabled="creating || !targetId" data-testid="board-create" @click="submit">
        {{ creating ? t('llc.boards.creating') : t('llc.boards.create') }}
      </BaseButton>
    </template>
  </BaseModal>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseFormField, BaseModal, httpErrorText } from '@autobot/ui'
import { useApiClient } from '@/plugins/api'
import { useKanbanBoardsApi, type BoardSummary } from '@/composables/llc/useKanbanBoardsApi'
import { useLatestRequest } from '@/composables/useLatestRequest'
import type { components } from '@/types/generated/api'
import { createLogger } from '@/utils/debugUtils'
import { CONTROL_CLASS } from './controlClass'

type Project = components['schemas']['ProjectResponse']
type Sprint = components['schemas']['SprintResponse']
interface OptionList<T extends Project | Sprint> { items: T[]; state: 'idle' | 'loading' | 'ready' | 'failed' }

/** A board shows the work still to do, so a sprint that is over is not offered. */
const ENDED_SPRINT = new Set(['closed', 'cancelled'])
const HINT_CLASS = 'm-0 text-sm text-autobot-text-secondary'

const props = defineProps<{ kind: BoardSummary['type']; companyId: string }>()
const emit = defineEmits<{ close: []; created: [board: BoardSummary] }>()

const { t } = useI18n()
const logger = createLogger('BoardCreateModal')
const api = useApiClient()
const { createKanbanBoard, createSprintBoard } = useKanbanBoardsApi()

const projects = reactive<OptionList<Project>>({ items: [], state: 'idle' })
const sprints = reactive<OptionList<Sprint>>({ items: [], state: 'idle' })
const projectId = ref('')
const sprintId = ref('')
const creating = ref(false)
const createError = ref('')

const targetId = computed(() => (props.kind === 'sprint' ? sprintId.value : projectId.value))
const nameOf = (options: (Project | Sprint)[], id: string): string => options.find((o) => o.id === id)?.name ?? ''
/** Without a name the server calls every board of a kind the same, and the list cannot tell them apart. */
const boardName = computed(() => {
  const project = nameOf(projects.items, projectId.value)
  return props.kind === 'sprint' ? `${nameOf(sprints.items, sprintId.value)} · ${project}` : `${project} Kanban`
})
const failedList = computed(() => {
  if (projects.state === 'failed') return { messageKey: 'llc.boards.projectsFailed', retry: loadProjects }
  if (sprints.state === 'failed') return { messageKey: 'llc.boards.sprintsFailed', retry: loadSprints }
  return null
})

async function loadProjects(): Promise<void> {
  projects.state = 'loading'
  try {
    projects.items = (await api.get<Project[]>(`/api/llc/companies/${props.companyId}/projects`)) ?? []
    projects.state = 'ready'
  } catch (err) {
    logger.error('Failed to load projects', err)
    projects.state = 'failed'
  }
}

// Only the sprints of the project chosen last may fill the list.
const sprintRequest = useLatestRequest()

async function loadSprints(): Promise<void> {
  const token = sprintRequest.begin()
  sprints.items = []
  sprints.state = 'loading'
  try {
    const found = (await api.get<Sprint[]>(`/api/llc/projects/${projectId.value}/sprints`)) ?? []
    if (!sprintRequest.isCurrent(token)) return
    sprints.items = found.filter((s) => !ENDED_SPRINT.has(s.status))
    sprints.state = 'ready'
  } catch (err) {
    if (!sprintRequest.isCurrent(token)) return
    logger.error('Failed to load sprints', err)
    sprints.state = 'failed'
  }
}

watch(projectId, () => {
  sprintId.value = ''
  if (props.kind === 'sprint') void loadSprints()
})
// A refusal is about the choice it answered, so it leaves with that choice.
watch(targetId, () => { createError.value = '' })

async function submit(): Promise<void> {
  if (!targetId.value || creating.value) return
  creating.value = true
  createError.value = ''
  try {
    const create = props.kind === 'sprint' ? createSprintBoard : createKanbanBoard
    emit('created', await create(props.companyId, targetId.value, boardName.value))
  } catch (err) {
    logger.error('Failed to create the board', err)
    createError.value = httpErrorText(err, t('llc.boards.createFailed'))
  } finally {
    creating.value = false
  }
}

onMounted(loadProjects)
</script>
