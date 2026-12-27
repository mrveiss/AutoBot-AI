<script setup lang="ts">
import { BaseButton, BaseTimeline, createDateFormatter } from '@autobot/ui'
import type { TimelineStatus } from '@autobot/ui'
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss
/**
 * Config History Tab (#1404)
 *
 * Timeline of configuration revisions with diff view and rollback.
 *
 * #13079: reaches the autobot backend through `useAutobotApi`, the SLM app's
 * single client for that backend, instead of a private `fetch` that sent only
 * `Bearer ${authStore.token}` (no `autobot_access_token` fallback, no 401
 * cleanup, no timeout).
 */

import { useI18n } from 'vue-i18n'
import { computed, ref, watch } from 'vue'
import {
  useAutobotApi,
  autobotApiErrorMessage,
  type ConfigRevision,
} from '@/composables/useAutobotApi'

const { t } = useI18n()
const api = useAutobotApi()
const revisions = ref<ConfigRevision[]>([])
const loading = ref(false)
const error = ref<string | null>(null)
const selectedRevision = ref<ConfigRevision | null>(null)
const showRollbackConfirm = ref(false)
const rollbackLoading = ref(false)

const entityType = ref('agent')
const entityId = ref('')

const entityTypes = [
  { value: 'agent', label: 'Agent' },
  { value: 'system', label: 'System' },
]

const systemEntities = ['settings', 'config', 'backend']

async function fetchRevisions() {
  if (!entityType.value || !entityId.value) return
  loading.value = true
  error.value = null
  selectedRevision.value = null
  try {
    revisions.value = await api.getConfigRevisions(entityType.value, entityId.value, 50)
  } catch (err) {
    error.value = autobotApiErrorMessage(err, t('agents.configHistoryTab.loadFailed'))
    revisions.value = []
  } finally {
    loading.value = false
  }
}

async function rollback(revisionId: string) {
  rollbackLoading.value = true
  try {
    await api.rollbackConfigRevision(entityType.value, entityId.value, revisionId)
    showRollbackConfirm.value = false
    selectedRevision.value = null
    await fetchRevisions()
  } catch (err) {
    error.value = autobotApiErrorMessage(err, t('agents.configHistoryTab.rollbackFailed'))
  } finally {
    rollbackLoading.value = false
  }
}

function selectRevision(rev: ConfigRevision) {
  selectedRevision.value = selectedRevision.value?.id === rev.id ? null : rev
  showRollbackConfirm.value = false
}

const SOURCE_STATUS: Record<string, TimelineStatus> = { rollback: 'warning', api: 'info' }

// The kit timeline reads `timestamp` and `status`; a revision keeps its own fields.
const timelineItems = computed(() =>
  revisions.value.map((rev) => ({
    ...rev,
    timestamp: rev.created_at,
    status: SOURCE_STATUS[rev.source] ?? ('neutral' as TimelineStatus),
  })),
)

function formatJson(obj: unknown): string {
  return JSON.stringify(obj, null, 2)
}

function sourceBadgeClass(source: string): string {
  return source === 'rollback' ? 'badge-orange' : source === 'api' ? 'badge-blue' : 'badge-gray'
}

const formatTime = createDateFormatter({ emptyText: '—' })

watch([entityType, entityId], () => {
  if (entityId.value) fetchRevisions()
})
</script>

<template>
  <div class="config-history-tab">
    <div v-if="error" class="error-banner">
      {{ error }}
      <button @click="error = null">{{ $t('agents.configHistoryTab.dismiss') }}</button>
    </div>

    <!-- Entity selector -->
    <div class="selector-bar">
      <div class="selector-group">
        <label>{{ $t('agents.configHistoryTab.entityType') }}</label>
        <select v-model="entityType">
          <option v-for="t in entityTypes" :key="t.value" :value="t.value">
            {{ t.label }}
          </option>
        </select>
      </div>
      <div class="selector-group">
        <label>{{ $t('agents.configHistoryTab.entityID') }}</label>
        <input
          v-if="entityType === 'agent'"
          v-model="entityId"
          :placeholder="$t('agents.configHistoryTab.eGOrchestratorChatRag')"
        />
        <select v-else v-model="entityId">
          <option value="" disabled>{{ $t('agents.configHistoryTab.select') }}</option>
          <option v-for="e in systemEntities" :key="e" :value="e">{{ e }}</option>
        </select>
      </div>
      <BaseButton @click="fetchRevisions" :disabled="!entityId">
        {{ $t('agents.configHistoryTab.loadHistory') }}
      </BaseButton>
    </div>

    <div v-if="loading" class="loading">{{ $t('agents.configHistoryTab.loadingRevisions') }}</div>

    <div v-else-if="revisions.length === 0 && entityId" class="empty-state">{{ $t('agents.configHistoryTab.noRevisionsFoundForValue0Value1', { value0: entityType, value1: entityId }) }}</div>

    <!-- Revision list -->
    <div v-else-if="revisions.length" class="revisions-layout">
      <div class="revisions-list">
        <h3>{{ $t('agents.configHistoryTab.revisionHistoryCount', { count: revisions.length }) }}</h3>
        <BaseTimeline
          :items="timelineItems"
          :label="$t('agents.configHistoryTab.revisionHistoryCount', { count: revisions.length })"
          :format-time="formatTime"
        >
          <template #item="{ item: rev }">
            <button
              type="button"
              class="revision-item"
              :class="{ selected: selectedRevision?.id === rev.id }"
              :aria-pressed="selectedRevision?.id === rev.id"
              @click="selectRevision(rev)"
            >
              <div class="revision-meta">
                <span :class="['source-badge', sourceBadgeClass(rev.source)]">{{ rev.source }}</span>
                <span class="revision-by">{{ rev.created_by }}</span>
                <time class="revision-time" :datetime="rev.created_at ?? undefined">{{ formatTime(rev.created_at) }}</time>
              </div>
              <div v-if="rev.changed_keys.length" class="changed-keys">
                {{ $t('agents.configHistoryTab.changedValue0', { value0: rev.changed_keys.join(', ') }) }}
              </div>
            </button>
          </template>
        </BaseTimeline>
      </div>

      <!-- Diff view -->
      <div v-if="selectedRevision" class="diff-panel">
        <div class="diff-header">
          <h3>{{ $t('agents.configHistoryTab.revisionDetails') }}</h3>
          <div class="diff-actions">
            <BaseButton variant="warning" size="sm"
              v-if="!showRollbackConfirm"
              @click="showRollbackConfirm = true"
            >
              {{ $t('agents.configHistoryTab.rollbackToThis') }}
            </BaseButton>
            <template v-else>
              <span class="confirm-text">{{ $t('agents.configHistoryTab.confirmRollback') }}</span>
              <BaseButton variant="error" size="sm"
                :disabled="rollbackLoading"
                @click="rollback(selectedRevision!.id)"
              >
                {{ rollbackLoading ? $t('agents.configHistoryTab.rollingBack') : $t('agents.configHistoryTab.yesRollback') }}
              </BaseButton>
              <BaseButton variant="secondary" size="sm" @click="showRollbackConfirm = false">
                {{ $t('agents.configHistoryTab.cancel') }}
              </BaseButton>
            </template>
          </div>
        </div>

        <div class="diff-meta">
          <span><strong>{{ $t('agents.configHistoryTab.source') }}</strong> {{ selectedRevision.source }}</span>
          <span><strong>{{ $t('agents.configHistoryTab.by') }}</strong> {{ selectedRevision.created_by }}</span>
          <span><strong>{{ $t('agents.configHistoryTab.at') }}</strong> {{ formatTime(selectedRevision.created_at) }}</span>
          <span v-if="selectedRevision.changed_keys.length">
            <strong>{{ $t('agents.configHistoryTab.changed') }}</strong> {{ selectedRevision.changed_keys.join(', ') }}
          </span>
        </div>

        <div class="diff-content">
          <div class="diff-column">
            <h4>{{ $t('agents.configHistoryTab.before') }}</h4>
            <pre class="json-view">{{ formatJson(selectedRevision.before_config) }}</pre>
          </div>
          <div class="diff-column">
            <h4>{{ $t('agents.configHistoryTab.after') }}</h4>
            <pre class="json-view">{{ formatJson(selectedRevision.after_config) }}</pre>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.selector-bar { display: flex; align-items: flex-end; gap: var(--spacing-4); margin-bottom: var(--spacing-6); background: var(--bg-secondary); padding: var(--spacing-4) var(--spacing-5); border-radius: var(--radius-xl); box-shadow: 0 1px 3px rgba(0,0,0,0.1); }
.selector-group { display: flex; flex-direction: column; gap: var(--spacing-1); }
.selector-group label { font-size: 13px; font-weight: 500; color: var(--text-secondary); }
.selector-group select, .selector-group input { padding: var(--spacing-2) var(--spacing-3); border: 1px solid var(--border-strong); border-radius: var(--radius-lg); font-size: var(--text-sm); min-width: 180px; }
.revisions-layout { display: grid; grid-template-columns: 400px 1fr; gap: var(--spacing-6); }
.revisions-list { background: var(--bg-secondary); border-radius: var(--radius-xl); box-shadow: 0 1px 3px rgba(0,0,0,0.1); padding: var(--spacing-5); max-height: 700px; overflow-y: auto; }
.revisions-list h3 { font-size: var(--text-lg); font-weight: 600; margin: 0 0 var(--spacing-4) 0; color: var(--text-primary); }
.revision-item { display: block; width: 100%; text-align: start; font: inherit; color: inherit; background: none; padding: var(--spacing-3); border-radius: var(--radius-lg); cursor: pointer; margin-bottom: var(--spacing-1); border: 1px solid transparent; }
.revision-item:hover { background: var(--bg-tertiary); }
.revision-item.selected { background: var(--color-primary-bg); border-color: var(--color-primary); }
.revision-meta { display: flex; align-items: center; gap: var(--spacing-2); flex-wrap: wrap; }
.source-badge { font-size: 10px; padding: 2px var(--spacing-2); border-radius: var(--radius-default); font-weight: 600; text-transform: uppercase; }
.badge-blue { background: var(--info-bg); color: var(--info-fg); }
.badge-orange { background: var(--color-warning-bg); color: var(--color-warning-hover); }
.badge-gray { background: var(--bg-tertiary); color: var(--muted); }
.revision-by { font-size: 13px; font-weight: 500; color: var(--text-primary); }
.revision-time { font-size: 11px; color: var(--text-secondary); margin-left: auto; }
.changed-keys { font-size: var(--text-xs); color: var(--text-secondary); margin-top: var(--spacing-1); }
.diff-panel { background: var(--bg-secondary); border-radius: var(--radius-xl); box-shadow: 0 1px 3px rgba(0,0,0,0.1); padding: var(--spacing-5); }
.diff-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: var(--spacing-4); }
.diff-header h3 { font-size: var(--text-lg); font-weight: 600; margin: 0; color: var(--text-primary); }
.diff-actions { display: flex; align-items: center; gap: var(--spacing-2); }
.confirm-text { font-size: 13px; color: var(--color-error); font-weight: 500; }
.diff-meta { display: flex; gap: var(--spacing-5); flex-wrap: wrap; font-size: 13px; color: var(--text-secondary); margin-bottom: var(--spacing-4); padding-bottom: var(--spacing-3); border-bottom: 1px solid var(--border); }
.diff-content { display: grid; grid-template-columns: 1fr 1fr; gap: var(--spacing-4); }
.diff-column h4 { font-size: var(--text-sm); font-weight: 600; margin: 0 0 var(--spacing-2) 0; color: var(--text-primary); }
.json-view { background: var(--surface2); border: 1px solid var(--border); border-radius: var(--radius-lg); padding: var(--spacing-3); font-family: 'IBM Plex Mono', monospace; font-size: var(--text-xs); line-height: 1.5; overflow-x: auto; max-height: 500px; overflow-y: auto; white-space: pre-wrap; word-break: break-word; }
.error-banner { background: var(--color-error-bg); border: 1px solid var(--color-error); color: var(--color-error-dark); padding: var(--spacing-3) var(--spacing-4); border-radius: var(--radius-lg); margin-bottom: var(--spacing-4); display: flex; justify-content: space-between; align-items: center; }
.loading { text-align: center; color: var(--text-secondary); padding: 60px; }
.empty-state { text-align: center; color: var(--text-secondary); padding: 60px; }
</style>
