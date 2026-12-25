<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025-2026 mrveiss -->
<script setup lang="ts">
import { ref, computed, onMounted, watch } from 'vue'
import { formatDuration, createDateFormatter } from '@/utils/formatHelpers'
import { useRoute, useRouter } from 'vue-router'
import UploadModal from '@/components/transcriber/UploadModal.vue'
import ProcessingProgress from '@/components/transcriber/ProcessingProgress.vue'
import RerunDialog from '@/components/transcriber/RerunDialog.vue'
import ProjectSpeakers from '@/components/transcriber/ProjectSpeakers.vue'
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

// Live progress returns with its route (#18746): the SSE /recordings/{id}/progress route is not served.
const LIVE_PROGRESS_ENABLED = false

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
  // Surface the new recording immediately; polling (or ProcessingProgress) drives it to done.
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
    if (!isInProgress(fresh)) settledRuns.value += 1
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

const formatDate = createDateFormatter({ emptyText: '—', invalidText: '—' })

// While live progress is off, a pending/processing recording is refreshed by polling its served GET.
const hasInProgress = computed(() => !LIVE_PROGRESS_ENABLED && recordings.value.some(isInProgress))
useRunPolling(hasInProgress, () =>
  Promise.all(recordings.value.filter(isInProgress).map((r) => onProcessingSettled(r.id))),
)

// Re-load when navigating directly between sibling project routes.
watch(projectId, (next, prev) => {
  if (next !== prev) load()
})

onMounted(load)
</script>

<template>
  <div class="project-detail-view">
    <header class="project-detail-header">
      <div class="project-detail-heading">
        <button type="button" class="btn btn-sm" @click="backToProjects">← {{ t('transcriber.project.back') }}</button>
        <h1 class="project-detail-title">{{ project?.name ?? t('transcriber.project.fallbackName') }}</h1>
      </div>
      <button type="button" class="btn btn-primary" :disabled="!project" @click="uploadOpen = true">
        {{ t('transcriber.project.upload') }}
      </button>
    </header>

    <p v-if="project?.description" class="project-detail-desc">{{ project.description }}</p>

    <div v-if="loading" class="recordings-state">{{ t('transcriber.project.loading') }}</div>

    <div v-else-if="error" class="recordings-state recordings-error">
      <p>{{ error }}</p>
      <button type="button" class="btn btn-sm" @click="load">{{ t('common.retry') }}</button>
    </div>

    <div v-else-if="!recordings.length" class="recordings-state">
      <p>{{ t('transcriber.project.empty') }}</p>
      <p>{{ t('transcriber.project.emptyHint') }}</p>
    </div>

    <ul v-else class="recordings-list">
      <li v-for="recording in recordings" :key="recording.id" class="recording-card">
        <div class="recording-main">
          <span class="recording-filename">{{ recording.filename }}</span>
          <span class="recording-meta">
            <span class="recording-status" :class="`recording-status-${recording.status}`">
              {{ t(`transcriber.project.status.${recording.status}`) }}
            </span>
            <span>{{ formatDuration(recording.duration, { style: 'clock', nullText: '—' }) }}</span>
            <span>{{ formatDate(recording.uploaded_at) }}</span>
          </span>

          <ProcessingProgress
            v-if="LIVE_PROGRESS_ENABLED && isInProgress(recording)"
            :recording-id="recording.id"
            class="recording-progress"
            @complete="onProcessingSettled(recording.id)"
            @error="onProcessingSettled(recording.id)"
          />

          <span
            v-else-if="recording.status === 'error'"
            class="recording-failure"
          >
            {{
              recording.failure_stage === 'QueueUnavailable'
                ? t('transcriber.rerun.queueUnavailable')
                : recording.failure_stage === 'Cancelled'
                  ? t('transcriber.rerun.cancelled')
                  : recording.failure_reason || t('transcriber.view.failed')
            }}
          </span>
        </div>

        <div class="recording-actions">
          <button
            type="button"
            class="btn btn-sm"
            :disabled="recording.status !== 'complete' && !recording.has_transcript"
            @click="openTranscript(recording)"
          >
            {{ t('transcriber.project.viewTranscript') }}
          </button>
          <button
            v-if="recording.status === 'pending'"
            type="button"
            class="btn btn-sm cancel-queued-button"
            @click="cancelQueued(recording)"
          >
            {{ t('transcriber.rerun.cancelQueued') }}
          </button>
          <!-- A processing run can be stale; the API refuses a live one (#23666). -->
          <button
            type="button"
            class="btn btn-sm rerun-button"
            @click="rerunTarget = recording"
          >
            {{ t('transcriber.rerun.action') }}
          </button>
          <button
            type="button"
            class="btn-icon"
            :aria-label="t('transcriber.project.delete', { name: recording.filename })"
            @click="deleteRecording(recording)"
          >
            ✕
          </button>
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

<style scoped>
.project-detail-view {
  display: flex;
  flex-direction: column;
  gap: 1rem;
  padding: 1rem;
}

.project-detail-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 1rem;
}

.project-detail-heading {
  display: flex;
  align-items: center;
  gap: 0.75rem;
}

.project-detail-title {
  margin: 0;
  font-size: var(--text-2xl, 1.5rem);
  font-weight: var(--font-medium, 600);
  color: var(--text-primary);
}

.project-detail-desc {
  margin: 0;
  color: var(--text-secondary);
}

.recordings-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 0.5rem;
  padding: 2rem;
  color: var(--text-secondary);
  text-align: center;
}

.recordings-error {
  color: var(--color-error);
}

.recordings-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}

.recording-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 1rem;
  padding: 0.75rem 1rem;
  border: 1px solid var(--border-default);
  border-radius: 0.5rem;
  background: var(--bg-card);
}

.recording-main {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  min-width: 0;
  flex: 1;
}

.recording-filename {
  font-weight: var(--font-medium, 600);
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.recording-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem;
  font-size: var(--text-xs, 0.75rem);
  color: var(--text-tertiary);
}

.recording-status {
  text-transform: capitalize;
  font-weight: var(--font-medium, 600);
}

.recording-status-complete {
  color: var(--color-success);
}

.recording-status-processing,
.recording-status-pending {
  color: var(--color-warning);
}

.recording-status-error {
  color: var(--color-error);
}

.recording-progress {
  margin-top: 0.25rem;
}

.recording-failure {
  font-size: var(--text-sm, 0.875rem);
  color: var(--color-error);
}

.recording-actions {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  flex-shrink: 0;
}
</style>
