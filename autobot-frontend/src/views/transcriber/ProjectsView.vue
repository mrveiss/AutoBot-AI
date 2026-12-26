<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025-2026 mrveiss -->
<script setup lang="ts">
import { BaseButton, EmptyState, PageHeader } from '@autobot/ui'
import { ref, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { useTranscriberApi, type Project } from '@/composables/transcriber/useTranscriberApi'
import { useTranscriberStore } from '@/stores/transcriber/useTranscriberStore'
import { createLogger } from '@/utils/debugUtils'
import { createDateFormatter } from '@/utils/formatHelpers'

const logger = createLogger('TranscriberProjectsView')

const router = useRouter()
const api = useTranscriberApi()
const store = useTranscriberStore()
const { t } = useI18n()

const projects = ref<Project[]>([])
const loading = ref(true)
const error = ref<string | null>(null)

// New-project form state.
const creating = ref(false)
const newName = ref('')
const newDescription = ref('')
const saving = ref(false)
const formError = ref<string | null>(null)

async function load() {
  loading.value = true
  error.value = null
  try {
    const list = await api.listProjects()
    projects.value = list
    store.setProjects(list)
  } catch (err) {
    logger.error('Failed to load projects', err)
    error.value = t('transcriber.projects.loadFailed')
  } finally {
    loading.value = false
  }
}

async function createProject() {
  const name = newName.value.trim()
  if (!name) {
    formError.value = t('transcriber.projects.nameRequired')
    return
  }
  saving.value = true
  formError.value = null
  try {
    const project = await api.createProject(name, newDescription.value.trim())
    newName.value = ''
    newDescription.value = ''
    creating.value = false
    await load()
    openProject(project.id)
  } catch (err) {
    logger.error('Failed to create project', err)
    formError.value = t('transcriber.projects.createFailed')
  } finally {
    saving.value = false
  }
}

async function deleteProject(project: Project) {
  if (!window.confirm(t('transcriber.projects.confirmDelete', { name: project.name }))) return
  try {
    await api.deleteProject(project.id)
    await load()
  } catch (err) {
    logger.error('Failed to delete project', err)
    error.value = t('transcriber.projects.deleteFailed')
  }
}

function openProject(projectId: number) {
  router.push({ name: 'transcriber-project-detail', params: { projectId: String(projectId) } })
}

const formatDate = createDateFormatter({ kind: 'date', emptyText: '—', invalidText: '—' })

onMounted(load)
</script>

<template>
  <div class="projects-view flex flex-col gap-5 p-4 md:p-6">
    <PageHeader class="projects-header" :title="t('transcriber.projects.title')" :subtitle="t('transcriber.projects.subtitle')">
      <template #actions>
        <BaseButton class="projects-new" :variant="creating ? 'outline' : 'primary'" :aria-expanded="creating" @click="creating = !creating">
          {{ creating ? t('common.cancel') : t('transcriber.projects.new') }}
        </BaseButton>
      </template>
    </PageHeader>

    <form v-if="creating" class="project-form flex flex-wrap items-end gap-3 rounded-lg border border-autobot-border bg-autobot-bg-elevated p-4" @submit.prevent="createProject">
      <label class="project-form-field flex min-w-0 flex-1 basis-60 flex-col gap-1 text-sm text-autobot-text-secondary">
        <span>{{ t('transcriber.projects.name') }}</span>
        <input
          v-model="newName"
          type="text"
          maxlength="120"
          class="rounded border border-autobot-border bg-autobot-bg-input p-2 text-autobot-text-primary"
          :placeholder="t('transcriber.projects.namePlaceholder')"
        />
      </label>
      <label class="project-form-field flex min-w-0 flex-[2] basis-72 flex-col gap-1 text-sm text-autobot-text-secondary">
        <span>{{ t('transcriber.projects.description') }}</span>
        <input
          v-model="newDescription"
          type="text"
          maxlength="500"
          class="rounded border border-autobot-border bg-autobot-bg-input p-2 text-autobot-text-primary"
        />
      </label>
      <BaseButton type="submit" :disabled="saving">
        {{ saving ? t('transcriber.projects.creating') : t('transcriber.projects.create') }}
      </BaseButton>
      <p v-if="formError" class="project-form-error basis-full text-sm text-autobot-error" role="alert">{{ formError }}</p>
    </form>

    <p v-if="loading" class="p-8 text-center text-autobot-text-secondary" role="status">{{ t('transcriber.projects.loading') }}</p>

    <div v-else-if="error" class="projects-error flex flex-col items-center gap-2 p-8 text-center text-autobot-error" role="alert">
      <p>{{ error }}</p>
      <BaseButton variant="outline" size="sm" @click="load">{{ t('common.retry') }}</BaseButton>
    </div>

    <EmptyState v-else-if="!projects.length" :title="t('transcriber.projects.empty')" :description="t('transcriber.projects.emptyHint')" />

    <ul v-else class="projects-list m-0 flex list-none flex-col overflow-hidden rounded-lg border border-autobot-border bg-autobot-bg-elevated p-0">
      <li v-for="project in projects" :key="project.id" class="project-card flex items-center gap-2 border-b border-autobot-border pe-3 last:border-b-0">
        <button type="button" class="project-card-main flex min-w-0 flex-1 cursor-pointer flex-col gap-0.5 break-words p-4 text-start hover:bg-autobot-bg-hover" @click="openProject(project.id)">
          <span class="font-semibold text-autobot-text-primary">{{ project.name }}</span>
          <span v-if="project.description" class="text-sm text-autobot-text-secondary">{{ project.description }}</span>
          <span class="text-xs text-autobot-text-secondary">{{ t('transcriber.projects.created', { date: formatDate(project.created_at) }) }}</span>
        </button>
        <BaseButton
          variant="ghost"
          size="sm"
          :aria-label="t('transcriber.projects.delete', { name: project.name })"
          @click="deleteProject(project)"
        >
          <span aria-hidden="true">✕</span>
        </BaseButton>
      </li>
    </ul>
  </div>
</template>
