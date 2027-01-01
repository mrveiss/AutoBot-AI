<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * LogViewer - Centralized log viewing and filtering
 *
 * Displays logs from all services with real-time updates and filtering.
 */

import { LOG_POLL_INTERVAL_MS, FLEET_LOG_PAGE_SIZE } from '@/constants/monitoring'
import { ref, computed, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { PollingPausedAlert, createLogger, createDateFormatter, ownValue } from '@autobot/ui'
import { throwUnlessLoaded, useDashboardPoller } from '@/composables/useDashboardPoller'
import { useSlmApi } from '@/composables/useSlmApi'
import ApplicationLogs from '@/components/monitoring/ApplicationLogs.vue'
import { getTimezoneOption } from '@/composables/useTimezone'
import { errorText } from '@/utils/errorText'

const logger = createLogger('LogViewer')
const { t, locale } = useI18n()

/**
 * Row rendered by this viewer — a client-side VIEW-MODEL, not a wire shape.
 *
 * Renamed from `LogEntry` in #13138: it collided with the generated
 * `components['schemas']['LogEntry']` (api/monitoring.py:128) while
 * deliberately remapping it — `severityToLevel` below turns `severity` into
 * `level` and `hostname`/`event_type` into `source`. Deriving it would have
 * replaced a working local shape with an unrelated wire shape.
 */
interface LogRow {
  timestamp: string
  level: 'debug' | 'info' | 'warning' | 'error' | 'critical'
  source: string
  message: string
  event_id?: string
  node_id?: string
}

const { getMonitoringLogs } = useSlmApi()

// Sub-tab: fleet events (existing NodeEvent-backed view) vs application logs (#11302)
type LogSubTab = 'fleetEvents' | 'appLogs'
const activeSubTab = ref<LogSubTab>('fleetEvents')

// State
const logs = ref<LogRow[]>([])
const isLoading = ref(false)
const isAutoRefresh = ref(true)
const searchQuery = ref('')
const selectedLevel = ref<string>('all')
const selectedSource = ref<string>('all')


// Available log levels and sources
const logLevels = ['all', 'debug', 'info', 'warning', 'error', 'critical']
const logSources = computed(() => {
  const sources = new Set(logs.value.map(l => l.source))
  return ['all', ...Array.from(sources).sort()]
})

// Filtered logs
const filteredLogs = computed(() => {
  return logs.value.filter(log => {
    // Level filter
    if (selectedLevel.value !== 'all' && log.level !== selectedLevel.value) {
      return false
    }
    // Source filter
    if (selectedSource.value !== 'all' && log.source !== selectedSource.value) {
      return false
    }
    // Search filter
    if (searchQuery.value) {
      const query = searchQuery.value.toLowerCase()
      return (
        log.message.toLowerCase().includes(query) ||
        log.source.toLowerCase().includes(query)
      )
    }
    return true
  })
})

// Log level styling
function getLevelClass(level: string): string {
  switch (level) {
    case 'debug': return 'bg-autobot-pill-idle-bg text-autobot-pill-idle-fg'
    case 'info': return 'bg-autobot-pill-info-bg text-autobot-pill-info-fg'
    case 'warning': return 'bg-autobot-pill-warn-bg text-autobot-pill-warn-fg'
    case 'error': return 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg'
    case 'critical': return 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg font-semibold'
    default: return 'bg-autobot-pill-idle-bg text-autobot-pill-idle-fg'
  }
}

const formatTimestamp = createDateFormatter({ kind: 'time', locale: () => locale.value, intl: () => ({ hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit', ...getTimezoneOption() }) })

const formatDate = createDateFormatter({ kind: 'date', locale: () => locale.value, intl: () => ({ month: 'short', day: 'numeric', ...getTimezoneOption() }) })

const severityToLevel: Record<string, LogRow['level']> = {
  debug: 'debug',
  info: 'info',
  warning: 'warning',
  error: 'error',
  critical: 'critical',
}

// Set while the latest fleet-log read failed; cleared by the next success
const logLoadError = ref<string | null>(null)

async function fetchLogs(): Promise<boolean> {
  isLoading.value = true
  try {
    const data = await getMonitoringLogs({ per_page: FLEET_LOG_PAGE_SIZE })
    logs.value = (data.logs ?? []).map(entry => ({
      timestamp: entry.timestamp,
      level: ownValue(severityToLevel, entry.severity, 'info'),
      source: entry.hostname || entry.event_type,
      message: entry.message,
      event_id: entry.event_id,
      node_id: entry.node_id,
    }))
    logLoadError.value = null
    return true
  } catch (err) {
    // #19887: keep the last good rows; a failed read is not an empty result
    logger.error('Failed to fetch logs:', err)
    logLoadError.value = errorText(err)
    return false
  } finally {
    isLoading.value = false
  }
}

function clearLogs() {
  logs.value = []
}

// #19482: shared dashboard policy (stop on unmount and after repeated failures, paused alert)
const logsPoller = useDashboardPoller(async () => {
  throwUnlessLoaded(await fetchLogs())
}, LOG_POLL_INTERVAL_MS)

// Refresh restarts the poller (also a paused one); with auto-refresh off it is a one-off read
function refreshLogs() {
  if (isAutoRefresh.value) logsPoller.start('')
  else void fetchLogs()
}

function toggleAutoRefresh() {
  isAutoRefresh.value = !isAutoRefresh.value
  if (isAutoRefresh.value) logsPoller.start('')
  else logsPoller.stop()
}

onMounted(() => {
  refreshLogs()
})
</script>

<template>
  <div class="p-6">
    <PollingPausedAlert :poller="logsPoller" :message="t('common.polling.paused')" :retry-label="t('common.polling.retry')" class="mb-6" @retry="logsPoller.start('')" />
    <!-- Header -->
    <div class="flex items-center justify-between mb-6">
      <h2 class="text-xl font-bold text-autobot-text-primary">{{ $t('monitoring.logViewer.logViewer') }}</h2>
      <div v-if="activeSubTab === 'fleetEvents'" class="flex items-center gap-2">
        <button
          @click="toggleAutoRefresh"
          :class="[
            'px-3 py-2 text-sm font-medium rounded-lg transition-colors flex items-center gap-2',
            isAutoRefresh
              ? 'bg-autobot-success-bg text-autobot-success'
              : 'bg-autobot-bg-tertiary text-autobot-text-secondary hover:bg-autobot-bg-active'
          ]"
        >
          <span :class="['w-2 h-2 rounded-full', isAutoRefresh ? 'bg-autobot-success animate-pulse' : 'bg-autobot-dot-idle']"></span>
          {{ isAutoRefresh ? $t('monitoring.logViewer.live') : $t('monitoring.logViewer.paused') }}
        </button>
        <button
          @click="refreshLogs"
          :disabled="isLoading"
          class="px-4 py-2 text-sm font-medium text-autobot-text-secondary bg-autobot-bg-secondary border border-autobot-border-strong rounded-lg hover:bg-autobot-bg-hover disabled:opacity-50"
        >
          {{ $t('monitoring.logViewer.refresh') }}
        </button>
        <button
          @click="clearLogs"
          class="px-4 py-2 text-sm font-medium text-autobot-text-secondary bg-autobot-bg-secondary border border-autobot-border-strong rounded-lg hover:bg-autobot-bg-hover"
        >
          {{ $t('monitoring.logViewer.clear') }}
        </button>
      </div>
    </div>

    <!-- Sub-tabs: fleet events (NodeEvent-backed) vs application logs (#11302) -->
    <div class="flex gap-1 mb-4 border-b border-autobot-border" role="tablist">
      <button
        role="tab"
        :aria-selected="activeSubTab === 'fleetEvents'"
        @click="activeSubTab = 'fleetEvents'"
        :class="[
          'px-4 py-2 text-sm font-medium border-b-2 -mb-px transition-colors',
          activeSubTab === 'fleetEvents'
            ? 'border-autobot-primary text-autobot-primary'
            : 'border-transparent text-autobot-text-tertiary hover:text-autobot-text-secondary'
        ]"
      >
        {{ $t('monitoring.logViewer.appLogs.fleetEvents') }}
      </button>
      <button
        role="tab"
        :aria-selected="activeSubTab === 'appLogs'"
        @click="activeSubTab = 'appLogs'"
        :class="[
          'px-4 py-2 text-sm font-medium border-b-2 -mb-px transition-colors',
          activeSubTab === 'appLogs'
            ? 'border-autobot-primary text-autobot-primary'
            : 'border-transparent text-autobot-text-tertiary hover:text-autobot-text-secondary'
        ]"
      >
        {{ $t('monitoring.logViewer.appLogs.applicationLogs') }}
      </button>
    </div>

    <template v-if="activeSubTab === 'fleetEvents'">
    <!-- Filters -->
    <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-4 mb-4">
      <div class="flex flex-wrap items-center gap-4">
        <!-- Search -->
        <div class="flex-1 min-w-[200px]">
          <input
            v-model="searchQuery"
            type="text"
            :placeholder="$t('monitoring.logViewer.searchLogs')"
            class="w-full px-3 py-2 text-sm border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary"
          />
        </div>

        <!-- Level Filter -->
        <div class="flex items-center gap-2">
          <label class="text-sm text-autobot-text-secondary">{{ $t('monitoring.logViewer.level') }}</label>
          <select
            v-model="selectedLevel"
            class="px-3 py-2 text-sm border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
          >
            <option v-for="level in logLevels" :key="level" :value="level">
              {{ level === 'all' ? $t('monitoring.logViewer.allLevels') : level.charAt(0).toUpperCase() + level.slice(1) }}
            </option>
          </select>
        </div>

        <!-- Source Filter -->
        <div class="flex items-center gap-2">
          <label class="text-sm text-autobot-text-secondary">{{ $t('monitoring.logViewer.source') }}</label>
          <select
            v-model="selectedSource"
            class="px-3 py-2 text-sm border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
          >
            <option v-for="source in logSources" :key="source" :value="source">
              {{ source === 'all' ? $t('monitoring.logViewer.allSources') : source }}
            </option>
          </select>
        </div>
      </div>
    </div>

    <!-- Log Count -->
    <div
      v-if="logLoadError"
      role="alert"
      class="bg-autobot-error-bg text-autobot-error border border-autobot-error-light rounded-lg px-4 py-2 mb-4 text-sm"
    >
      {{ $t('monitoring.logViewer.loadError', { error: logLoadError }) }}
    </div>

    <div class="text-sm text-autobot-text-tertiary mb-2">{{ $t('monitoring.logViewer.showingCountOfCount2Entries', { count: filteredLogs.length, count2: logs.length }) }}</div>

    <!-- Log Table -->
    <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border overflow-hidden">
      <div class="overflow-x-auto max-h-[600px] overflow-y-auto">
        <table class="min-w-full divide-y divide-autobot-border">
          <thead class="bg-autobot-bg-secondary sticky top-0">
            <tr>
              <th class="px-4 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase tracking-wider w-24">
                {{ $t('monitoring.logViewer.time') }}
              </th>
              <th class="px-4 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase tracking-wider w-20">
                {{ $t('monitoring.logViewer.level1') }}
              </th>
              <th class="px-4 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase tracking-wider w-32">
                {{ $t('monitoring.logViewer.source1') }}
              </th>
              <th class="px-4 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase tracking-wider">
                {{ $t('monitoring.logViewer.message') }}
              </th>
            </tr>
          </thead>
          <tbody class="bg-autobot-bg-secondary divide-y divide-autobot-border">
            <tr
              v-for="(log, index) in filteredLogs"
              :key="index"
              class="hover:bg-autobot-bg-hover"
            >
              <td class="px-4 py-2 whitespace-nowrap text-xs text-autobot-text-tertiary">
                <div>{{ formatTimestamp(log.timestamp) }}</div>
                <div class="text-autobot-text-tertiary">{{ formatDate(log.timestamp) }}</div>
              </td>
              <td class="px-4 py-2 whitespace-nowrap">
                <span :class="['px-2 py-0.5 text-xs rounded-sm', getLevelClass(log.level)]">
                  {{ log.level.toUpperCase() }}
                </span>
              </td>
              <td class="px-4 py-2 whitespace-nowrap text-sm text-autobot-text-secondary">
                {{ log.source }}
              </td>
              <td class="px-4 py-2 text-sm text-autobot-text-primary font-mono">
                {{ log.message }}
              </td>
            </tr>
            <tr v-if="filteredLogs.length === 0">
              <td colspan="4" class="px-4 py-8 text-center text-autobot-text-tertiary">
                {{ isLoading ? $t('monitoring.logViewer.loadingLogs') : logLoadError ? $t('monitoring.logViewer.loadError', { error: logLoadError }) : $t('monitoring.logViewer.noLogsFound') }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
    </template>

    <!-- Kept while the other tab shows, so its node and filters are not lost -->
    <ApplicationLogs v-show="activeSubTab === 'appLogs'" />
  </div>
</template>
