<script setup lang="ts">
/**
 * ConnectorHistoryPanel — per-connector sync history + live progress indicator.
 *
 * Issue #8149: shows past syncs with status badges, duration, source counts,
 * expandable per-source errors and warnings (#24337), and a live progress bar while a sync is
 * in-flight (polls every 5s, stops on terminal status).
 */

import { ref, computed, onMounted, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseBadge, BaseButton, createRecencyFormatter } from '@autobot/ui'
import { useConnectorJob, fetchConnectorHistory } from '@/composables/knowledge/useConnectorJob'
import { formatDuration } from '@/utils/formatHelpers'
import { createLogger } from '@/utils/debugUtils'
import type { ConnectorHistoryEntry } from '@/types/knowledgeBase'

const logger = createLogger('ConnectorHistoryPanel')

const props = defineProps<{
  connectorId: string
  /** When true, immediately start polling for in-flight job state. */
  syncActive?: boolean
}>()

const emit = defineEmits<{
  close: []
}>()

const history = ref<ConnectorHistoryEntry[]>([])
const historyLoading = ref(false)
const expandedRows = ref<Set<number>>(new Set())

const { t, locale } = useI18n()
const formatTimeAgo = createRecencyFormatter({ justNow: () => t('common.justNow'), locale: () => locale.value, invalidText: '—' })
const { jobState, isPolling, pollFailed, start: startPoll, stop: stopPoll } = useConnectorJob()

let latestHistoryRequest = 0
let appliedHistoryRequest = 0

async function loadHistory() {
  const request = ++latestHistoryRequest
  historyLoading.value = true
  try {
    const entries = await fetchConnectorHistory(props.connectorId)
    // #20755: apply a response unless a newer one is already shown. Dropping it merely because a
    // newer request exists would show nothing if that newer request then fails.
    if (request > appliedHistoryRequest) {
      appliedHistoryRequest = request
      history.value = entries
    }
  } catch (err) {
    logger.error('Failed to load history', err)
  } finally {
    if (request === latestHistoryRequest) historyLoading.value = false
  }
}

onMounted(() => {
  loadHistory()
  if (props.syncActive) {
    startPoll(props.connectorId)
  }
})

watch(() => props.syncActive, (active) => {
  if (active) startPoll(props.connectorId)
  else stopPoll()
})

watch(isPolling, (active) => {
  // However polling ended, a job may have left a history row: one finished between polls reads as none.
  if (!active) {
    loadHistory()
  }
})

function toggleRow(index: number) {
  if (expandedRows.value.has(index)) {
    expandedRows.value.delete(index)
  } else {
    expandedRows.value.add(index)
  }
}

function statusVariant(status: string | null): 'success' | 'error' | 'warning' | 'neutral' {
  switch (status) {
    case 'success': return 'success'
    case 'failed': return 'error'
    case 'partial': return 'warning'
    default: return 'neutral'
  }
}

const progressPercent = computed(() => {
  const j = jobState.value
  if (!j || j.sources_total === 0) return 0
  return Math.round((j.sources_done / j.sources_total) * 100)
})

function errorList(entry: ConnectorHistoryEntry): string[] {
  return Array.isArray(entry.errors) ? entry.errors : []
}

function warningList(entry: ConnectorHistoryEntry): string[] {
  return Array.isArray(entry.warnings) ? entry.warnings : []
}

function hasDetails(entry: ConnectorHistoryEntry): boolean {
  return errorList(entry).length + warningList(entry).length > 0
}

const DURATION_OPTIONS = { style: 'secondsCompact' } as const
</script>

<template>
  <div class="history-panel">
    <div class="panel-header">
      <h3 class="panel-title">{{ t('knowledge.connectors.history.title') }}</h3>
      <button class="close-btn" :aria-label="t('common.close')" @click="emit('close')">✕</button>
    </div>

    <BaseAlert v-if="pollFailed" variant="error" data-testid="job-status-failed">
      {{ t('knowledge.connectors.jobStatusFailed') }}
      <BaseButton size="sm" variant="secondary" data-testid="job-status-retry" @click="startPoll(props.connectorId)">
        {{ t('common.retry') }}
      </BaseButton>
    </BaseAlert>

    <!-- Live job progress -->
    <div v-if="isPolling || (jobState && (jobState.status === 'starting' || jobState.status === 'running'))" class="live-job">
      <div class="live-header">
        <BaseBadge variant="warning" size="xs">{{ t('knowledge.connectors.history.running') }}</BaseBadge>
        <span class="live-worker">{{ jobState?.worker_id }}</span>
      </div>
      <div class="progress-bar-track" role="progressbar" :aria-valuenow="progressPercent" aria-valuemin="0" aria-valuemax="100">
        <div class="progress-bar-fill" :style="{ width: progressPercent + '%' }" />
      </div>
      <div class="live-counts">
        {{ t('knowledge.connectors.history.sources', {
          done: jobState?.sources_done ?? 0,
          total: jobState?.status === 'running' ? jobState.sources_total : '?',
        }) }}
        <span v-if="jobState && jobState.sources_failed > 0" class="failed-count">
          ({{ t('knowledge.connectors.history.failedSources', { count: jobState.sources_failed }) }})
        </span>
      </div>
    </div>

    <!-- History list -->
    <div v-if="historyLoading" class="loading-state">{{ t('knowledge.connectors.loadingHistory') }}</div>
    <div v-else-if="history.length === 0" class="empty-state">{{ t('knowledge.connectors.noSyncHistory') }}</div>
    <ul v-else class="history-list">
      <li
        v-for="(entry, idx) in history"
        :key="idx"
        class="history-row"
        :class="{ expanded: expandedRows.has(idx) }"
      >
        <div class="row-main" @click="hasDetails(entry) && toggleRow(idx)">
          <BaseBadge :variant="statusVariant(entry.status)" size="xs">
            {{ entry.status ?? '?' }}
          </BaseBadge>
          <span class="row-time">{{ entry.started_at ? formatTimeAgo(entry.started_at) : '?' }}</span>
          <span class="row-duration">{{ formatDuration(entry.duration_seconds, DURATION_OPTIONS) }}</span>
          <span class="row-counts">
            +{{ entry.added ?? 0 }} ~{{ entry.updated ?? 0 }} -{{ entry.deleted ?? 0 }}
          </span>
          <span class="row-sources" v-if="entry.sources_total">
            {{ t('knowledge.connectors.history.sources', { done: entry.sources_done ?? 0, total: entry.sources_total }) }}
          </span>
          <BaseButton
            v-if="hasDetails(entry)"
            variant="ghost"
            size="xs"
            data-testid="history-details-toggle"
            :aria-expanded="expandedRows.has(idx)"
            @click.stop="toggleRow(idx)"
          >
            <span v-if="errorList(entry).length > 0" class="row-errors">
              {{ t('knowledge.connectors.history.errorCount', { count: errorList(entry).length }) }}
            </span>
            <span v-if="warningList(entry).length > 0" class="ms-2 font-mono text-[var(--warn-fg)] underline decoration-dotted">
              {{ t('knowledge.connectors.history.warningCount', { count: warningList(entry).length }) }}
            </span>
          </BaseButton>
        </div>
        <template v-if="expandedRows.has(idx)">
          <div v-if="errorList(entry).length > 0" data-testid="history-errors">
            <h4 class="m-0 px-3 pt-2 text-xs font-semibold">{{ t('knowledge.connectors.history.errorsHeading') }}</h4>
            <ul class="error-list">
              <li v-for="(err, ei) in errorList(entry)" :key="ei" class="error-item">{{ err }}</li>
            </ul>
          </div>
          <div v-if="warningList(entry).length > 0" data-testid="history-warnings">
            <h4 class="m-0 px-3 pt-2 text-xs font-semibold">{{ t('knowledge.connectors.history.warningsHeading') }}</h4>
            <ul class="m-0 flex max-h-30 list-none flex-col gap-1 overflow-y-auto border-t border-[var(--border-default)] bg-[var(--color-warning-bg)] px-3 py-2">
              <li
                v-for="(warning, wi) in warningList(entry)"
                :key="wi"
                class="break-all font-mono text-xs leading-snug text-[var(--warn-fg)]"
              >
                {{ warning }}
              </li>
            </ul>
          </div>
        </template>
      </li>
    </ul>
  </div>
</template>

<style scoped>
.history-panel {
  background: var(--bg-card);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-default);
  padding: var(--spacing-4);
  max-height: 480px;
  display: flex;
  flex-direction: column;
  gap: var(--spacing-3);
}

.panel-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.panel-title {
  font-size: var(--text-sm);
  font-weight: 600;
  color: var(--text-primary);
  font-family: var(--font-sans);
  margin: 0;
}

.close-btn {
  background: none;
  border: none;
  cursor: pointer;
  color: var(--text-tertiary);
  font-size: var(--text-xs);
  padding: var(--spacing-1);
  line-height: 1;
}

/* Live job */
.live-job {
  padding: var(--spacing-3);
  background: var(--bg-secondary);
  border-radius: var(--radius-xs);
  display: flex;
  flex-direction: column;
  gap: var(--spacing-2);
}

.live-header {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
}

.live-worker {
  font-size: var(--text-xs);
  color: var(--text-tertiary);
  font-family: var(--font-mono);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.progress-bar-track {
  height: 6px;
  background: var(--border-default);
  border-radius: 3px;
  overflow: hidden;
}

.progress-bar-fill {
  height: 100%;
  background: var(--color-info);
  border-radius: 3px;
  transition: width 0.4s ease;
}

.live-counts {
  font-size: var(--text-xs);
  color: var(--text-secondary);
  font-family: var(--font-mono);
}

.failed-count {
  color: var(--alert-text);
}

/* History list */
.loading-state,
.empty-state {
  font-size: var(--text-sm);
  color: var(--text-tertiary);
  text-align: center;
  padding: var(--spacing-4) 0;
}

.history-list {
  list-style: none;
  padding: 0;
  margin: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: var(--spacing-1);
}

.history-row {
  border-radius: var(--radius-xs);
  border: 1px solid var(--border-default);
  overflow: hidden;
}

.row-main {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  padding: var(--spacing-2) var(--spacing-3);
  cursor: default;
  font-size: var(--text-xs);
  font-family: var(--font-sans);
}

.history-row.expanded .row-main {
  background: var(--bg-secondary);
}

.row-time {
  color: var(--text-secondary);
  flex: 1;
}

.row-duration {
  color: var(--text-tertiary);
  font-family: var(--font-mono);
  min-width: 48px;
  text-align: right;
}

.row-counts {
  color: var(--text-tertiary);
  font-family: var(--font-mono);
}

.row-sources {
  color: var(--text-tertiary);
  font-family: var(--font-mono);
}

.row-errors {
  color: var(--alert-text);
  font-family: var(--font-mono);
  cursor: pointer;
  text-decoration: underline dotted;
}

/* Error expansion */
.error-list {
  list-style: none;
  padding: var(--spacing-2) var(--spacing-3);
  margin: 0;
  background: var(--color-error-bg);
  border-top: 1px solid var(--border-default);
  display: flex;
  flex-direction: column;
  gap: var(--spacing-1);
  max-height: 120px;
  overflow-y: auto;
}

.error-item {
  font-size: var(--text-xs);
  font-family: var(--font-mono);
  color: var(--alert-text);
  word-break: break-all;
  line-height: 1.4;
}
</style>
