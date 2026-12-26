<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025-2026 mrveiss -->
<script setup lang="ts">
import { BaseBadge, BaseButton, EmptyState, PageHeader, type BadgeVariant } from '@autobot/ui'
import { ref, computed, onMounted, watch } from 'vue'
import { formatDuration, createDateFormatter } from '@/utils/formatHelpers'
import { useRoute, useRouter } from 'vue-router'
import UploadModal from '@/components/transcriber/UploadModal.vue'
import ProcessingProgress from '@/components/transcriber/ProcessingProgress.vue'
import RerunDialog from '@/components/transcriber/RerunDialog.vue'
import ProjectSpeakers from '@/components/transcriber/ProjectSpeakers.vue'
import { failureKey } from '@/composables/transcriber/failureReason'
import { useRunPolling } from '@/composables/transcriber/useRunPolling'
import { useI18n } from 'vue-i18n'
import {
  useTranscriberApi,
  type Project,
  type Recording,
} from '@/composables/transcriber/useTranscriberApi'
import { useTranscriberStore } from '@/stores/transcriber/useTranscriberStore'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('TranscriberProjectDetailView')

// A browser allows few connections to one server: only this many recordings are followed by their stream.
const MAX_STREAMS = 3

const route = useRoute()
const router = useRouter()
const api = useTranscriberApi()
const store = useTranscriberStore()

const projectId = computed(() => Number(route.params.projectId))

const project = ref<Project | null>(null)
const recordings = ref<Recording[]>([])
const loading = ref(true)
const error = ref<string | null>(null)
const uploadOpen = ref(false)
const rerunTarget = ref<Recording | null>(null)
// Bumped when a recording settles: a finished run can add project speakers (#23669).
const settledRuns = ref(0)
const { t } = useI18n()

async function loadRecordings() {
  const list = await api.listRecordings(projectId.value)
  recordings.value = list
  live.value.clear() // no stream has delivered for the list as it now is
  store.setRecordings(list)
}

async function load() {
  loading.value = true
  error.value = null
  try {
    project.value = await api.getProject(projectId.value)
    store.setActiveProject(project.value)
    await loadRecordings()
  } catch (err) {
    logger.error('Failed to load project', err)
    error.value = t('transcriber.project.loadFailed')
  } finally {
    loading.value = false
  }
}

function onUploaded(recording: Recording) {
  // Surface the new recording immediately; its progress stream, or polling, drives it to done.
  recordings.value = [recording, ...recordings.value]
  store.setRecordings(recordings.value)
}

function onQueued(recording: Recording) {
  recordings.value = recordings.value.map((r) => (r.id === recording.id ? recording : r))
  store.setRecordings(recordings.value)
}

// A run the queue lost would block every correction until it is taken back (#23666).
async function cancelQueued(recording: Recording) {
  try {
    onQueued(await api.cancelQueuedRun(recording.id))
  } catch (err) {
    logger.warn('Failed to cancel the queued run', err)
    await onProcessingSettled(recording.id) // most likely a worker has started it: show that
  }
}

// A recording finished (or failed) processing — refresh its row from the server.
async function onProcessingSettled(recordingId: number) {
  try {
    const fresh = await api.getRecording(recordingId)
    const idx = recordings.value.findIndex((r) => r.id === recordingId)
    if (idx !== -1) recordings.value[idx] = fresh
    if (!isInProgress(fresh)) {
      settledRuns.value += 1
      live.value.delete(recordingId)
    }
  } catch (err) {
    logger.warn('Failed to refresh recording after processing', err)
  }
}

async function deleteRecording(recording: Recording) {
  if (!window.confirm(t('transcriber.project.confirmDelete', { name: recording.filename }))) return
  try {
    await api.deleteRecording(recording.id)
    recordings.value = recordings.value.filter((r) => r.id !== recording.id)
    store.setRecordings(recordings.value)
  } catch (err) {
    logger.error('Failed to delete recording', err)
    error.value = t('transcriber.project.deleteFailed')
  }
}

function openTranscript(recording: Recording) {
  router.push({
    name: 'transcriber-transcript',
    params: { projectId: String(projectId.value), recordingId: String(recording.id) },
  })
}

function backToProjects() {
  router.push({ name: 'transcriber-projects' })
}

function isInProgress(r: Recording): boolean {
  return r.status === 'pending' || r.status === 'processing'
}

const STATUS_VARIANTS: Record<Recording['status'], BadgeVariant> = {
  pending: 'warning',
  processing: 'warning',
  complete: 'success',
  error: 'error',
}

const formatDate = createDateFormatter({ emptyText: '—', invalidText: '—' })

const followed = computed(() => new Set(recordings.value.filter(isInProgress).slice(0, MAX_STREAMS).map((r) => r.id)))
// The recordings whose stream is delivering; every other one in progress is polled.
const live = ref(new Set<number>())
const polled = computed(() => recordings.value.filter((r) => isInProgress(r) && !live.value.has(r.id)))
useRunPolling(computed(() => polled.value.length > 0), () =>
  Promise.all(polled.value.map((r) => onProcessingSettled(r.id))),
)

function onLive(recordingId: number, on: boolean) {
  if (on) live.value.add(recordingId)
  else live.value.delete(recordingId)
}

// Re-load when navigating directly between sibling project routes.
watch(projectId, (next, prev) => {
  if (next !== prev) load()
})

onMounted(load)
</script>

<template>
  <div class="project-detail-view flex flex-col gap-5 p-4 md:p-6">
    <PageHeader>
      <template #title>
        <span class="project-title block whitespace-normal break-all">{{ project?.name ?? t('transcriber.project.fallbackName') }}</span>
      </template>
      <template #leading>
        <BaseButton variant="outline" size="sm" @click="backToProjects">← {{ t('transcriber.project.back') }}</BaseButton>
      </template>
      <template #actions>
        <BaseButton :disabled="!project" @click="uploadOpen = true">{{ t('transcriber.project.upload') }}</BaseButton>
      </template>
    </PageHeader>
    <p v-if="project?.description" class="project-description m-0 break-words text-sm text-autobot-text-secondary">
      {{ project.description }}
    </p>

    <p v-if="loading" class="p-8 text-center text-autobot-text-secondary" role="status">{{ t('transcriber.project.loading') }}</p>

    <div v-else-if="error" class="recordings-error flex flex-col items-center gap-2 p-8 text-center text-autobot-error" role="alert">
      <p>{{ error }}</p>
      <BaseButton variant="outline" size="sm" @click="load">{{ t('common.retry') }}</BaseButton>
    </div>

    <EmptyState v-else-if="!recordings.length" :title="t('transcriber.project.empty')" :description="t('transcriber.project.emptyHint')" />

    <ul v-else class="recordings-list m-0 flex list-none flex-col overflow-hidden rounded-lg border border-autobot-border bg-autobot-bg-elevated p-0">
      <li v-for="recording in recordings" :key="recording.id" class="recording-card flex flex-wrap items-center gap-3 border-b border-autobot-border px-4 py-3 last:border-b-0">
        <div class="recording-main flex min-w-0 flex-1 basis-60 flex-col gap-1">
          <span class="break-words font-mono text-sm font-semibold text-autobot-text-primary">{{ recording.filename }}</span>
          <span class="flex flex-wrap items-center gap-3 text-xs text-autobot-text-secondary">
            <BaseBadge :variant="STATUS_VARIANTS[recording.status]" size="sm">
              {{ t(`transcriber.project.status.${recording.status}`) }}
            </BaseBadge>
            <span>{{ formatDuration(recording.duration, { style: 'clock', nullText: '—' }) }}</span>
            <span>{{ formatDate(recording.uploaded_at) }}</span>
          </span>

          <ProcessingProgress
            v-if="followed.has(recording.id)"
            :recording-id="recording.id"
            class="mt-1"
            @changed="onProcessingSettled(recording.id)"
            @live="onLive(recording.id, $event)"
          />

          <span
            v-if="recording.status === 'error'"
            class="recording-failure text-sm text-autobot-error"
          >
            {{ t(failureKey(recording)) }}
          </span>
        </div>

        <div class="recording-actions flex flex-wrap items-center gap-2">
          <BaseButton
            class="view-transcript"
            variant="outline"
            size="sm"
            :disabled="recording.status !== 'complete' && !recording.has_transcript"
            @click="openTranscript(recording)"
          >
            {{ t('transcriber.project.viewTranscript') }}
          </BaseButton>
          <BaseButton
            v-if="recording.status === 'pending'"
            class="cancel-queued-button"
            variant="outline"
            size="sm"
            @click="cancelQueued(recording)"
          >
            {{ t('transcriber.rerun.cancelQueued') }}
          </BaseButton>
          <!-- A processing run can be stale; the API refuses a live one (#23666). -->
          <BaseButton class="rerun-button" variant="outline" size="sm" @click="rerunTarget = recording">
            {{ t('transcriber.rerun.action') }}
          </BaseButton>
          <BaseButton
            variant="ghost"
            size="sm"
            :aria-label="t('transcriber.project.delete', { name: recording.filename })"
            @click="deleteRecording(recording)"
          >
            <span aria-hidden="true">✕</span>
          </BaseButton>
        </div>
      </li>
    </ul>

    <ProjectSpeakers v-if="project" :project-id="projectId" :revision="settledRuns" />

    <RerunDialog :recording="rerunTarget" @close="rerunTarget = null" @queued="onQueued" />

    <UploadModal
      v-if="project"
      :project-id="projectId"
      :open="uploadOpen"
      @close="uploadOpen = false"
      @uploaded="onUploaded"
    />
  </div>
</template>
