<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * MetricsDetailsView - Comprehensive metrics dashboard
 * Issue #896 - SLM Metrics Dashboard
 */

import { MONITORING_POLL_INTERVAL_MS, errorRateLevel } from '@/constants/monitoring'
import { formatFleetTime } from '@/composables/useTimezone'
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { PollingPausedAlert, createLogger, saveTextFile } from '@autobot/ui'
import { throwUnlessLoaded, useDashboardPoller } from '@/composables/useDashboardPoller'
import { useFigureText } from '@/composables/useFigureText'
import { useFleetMetrics } from '@/composables/useFleetMetrics'
import FleetMetricsCard from '@/components/monitoring/FleetMetricsCard.vue'
import NodeMetricsGrid from '@/components/monitoring/NodeMetricsGrid.vue'

const logger = createLogger('MetricsDetailsView')

const {
  fleetMetrics,
  performanceOverview,
  npuFleetMetrics,
  prometheusExport,
  isLoading,
  error,
  lastUpdate,
  refreshMetrics,
  fetchPrometheusExport,
} = useFleetMetrics({ autoFetch: false, pollInterval: 0 })

const { t } = useI18n()
const shown = useFigureText()

const showNPUMetrics = ref(false)
const ERROR_RATE_CLASS = { critical: 'text-autobot-error', warn: 'text-autobot-warning', ok: 'text-autobot-success' } as const
const errorRateClass = (percent: number): string => ERROR_RATE_CLASS[errorRateLevel(percent)]

const REFRESH_INTERVAL_MS = MONITORING_POLL_INTERVAL_MS

async function loadMetrics() {
  const loaded = await refreshMetrics()
  // Check if NPU nodes exist
  if (npuFleetMetrics.value && npuFleetMetrics.value.total_nodes) {
    showNPUMetrics.value = true
  }
  return loaded
}

async function downloadPrometheusMetrics() {
  await fetchPrometheusExport()
  if (prometheusExport.value) {
    saveTextFile(prometheusExport.value, `prometheus-metrics-${Date.now()}.txt`, 'text/plain')
  }
}

function handleNodeSelect(nodeId: string) {
  // Navigate to node details or show modal
  logger.debug('Selected node:', nodeId)
  // TODO: Implement node detail view
}

// #19482: the shared dashboard policy (stop on unmount and after repeated failures, paused alert)
const metricsPoller = useDashboardPoller(async () => {
  throwUnlessLoaded(await loadMetrics())
}, REFRESH_INTERVAL_MS)

/** Refresh and Retry: clear the shown error, then restart (also a paused) poller. */
function restartPolling() {
  error.value = null
  metricsPoller.start('')
}

onMounted(() => metricsPoller.start(''))
</script>

<template>
  <div class="p-6 space-y-6">
    <PollingPausedAlert :poller="metricsPoller" :message="t('common.polling.paused')" :retry-label="t('common.polling.retry')" @retry="restartPolling" />
    <!-- Header -->
    <div class="flex items-center justify-between">
      <div>
        <h2 class="text-2xl font-bold text-autobot-text-primary">{{ $t('monitoring.metricsDetailsView.metricsDetails') }}</h2>
        <p class="text-sm text-autobot-text-tertiary mt-1">
          {{ $t('monitoring.metricsDetailsView.realTimeFleetAnd') }}
          <span v-if="lastUpdate" class="ml-2">{{ $t('monitoring.metricsDetailsView.lastUpdatedValue0', { value0: formatFleetTime(lastUpdate) }) }}</span>
        </p>
      </div>
      <div class="flex gap-2">
        <button
          @click="restartPolling"
          :disabled="isLoading"
          class="px-4 py-2 text-sm font-medium text-autobot-text-on-primary bg-autobot-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2"
        >
          <svg
            :class="['w-4 h-4', { 'animate-spin': isLoading }]"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
          </svg>
          {{ $t('monitoring.metricsDetailsView.refresh') }}
        </button>
        <button
          @click="downloadPrometheusMetrics"
          class="px-4 py-2 text-sm font-medium text-autobot-text-secondary bg-autobot-bg-secondary border border-autobot-border-strong rounded-lg hover:bg-autobot-bg-hover flex items-center gap-2"
        >
          <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" />
          </svg>
          {{ $t('monitoring.metricsDetailsView.exportPrometheus') }}
        </button>
      </div>
    </div>

    <!-- Error Alert -->
    <div v-if="error" class="bg-autobot-error-bg border border-autobot-error-light rounded-lg p-4">
      <div class="flex items-start gap-3">
        <svg class="w-5 h-5 text-autobot-error mt-0.5" fill="currentColor" viewBox="0 0 20 20">
          <path fill-rule="evenodd" d="M10 18a8 8 0 100-16 8 8 0 000 16zM8.707 7.293a1 1 0 00-1.414 1.414L8.586 10l-1.293 1.293a1 1 0 101.414 1.414L10 11.414l1.293 1.293a1 1 0 001.414-1.414L11.414 10l1.293-1.293a1 1 0 00-1.414-1.414L10 8.586 8.707 7.293z" clip-rule="evenodd" />
        </svg>
        <div class="flex-1">
          <h3 class="text-sm font-medium text-autobot-error">{{ $t('monitoring.metricsDetailsView.errorLoadingMetrics') }}</h3>
          <p class="text-sm text-autobot-error mt-1">{{ error }}</p>
        </div>
      </div>
    </div>

    <!-- Fleet Metrics Card -->
    <FleetMetricsCard :metrics="fleetMetrics" :loading="isLoading" />

    <!-- Node Metrics Grid -->
    <NodeMetricsGrid
      :nodes="fleetMetrics?.nodes || []"
      :loading="isLoading"
      @select-node="handleNodeSelect"
    />

    <!-- Performance Metrics Panel -->
    <div v-if="performanceOverview" class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
      <h3 class="text-lg font-semibold text-autobot-text-primary mb-4">{{ $t('monitoring.metricsDetailsView.performanceMetrics') }}</h3>
      <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-6">
        <div class="space-y-2">
          <div class="text-sm font-medium text-autobot-text-tertiary">{{ $t('monitoring.metricsDetailsView.avgResponseTime') }}</div>
          <div class="text-3xl font-bold text-autobot-text-primary">
            {{ performanceOverview.avg_response_time_ms.toFixed(0) }}ms
          </div>
        </div>
        <div class="space-y-2">
          <div class="text-sm font-medium text-autobot-text-tertiary">{{ $t('monitoring.metricsDetailsView.p95ResponseTime') }}</div>
          <div class="text-3xl font-bold text-autobot-text-primary">
            {{ performanceOverview.p95_response_time_ms.toFixed(0) }}ms
          </div>
        </div>
        <div class="space-y-2">
          <div class="text-sm font-medium text-autobot-text-tertiary">{{ $t('monitoring.metricsDetailsView.requestRate') }}</div>
          <div class="text-3xl font-bold text-autobot-text-primary">
            {{ performanceOverview.request_rate.toFixed(1) }}/s
          </div>
        </div>
        <div class="space-y-2">
          <div class="text-sm font-medium text-autobot-text-tertiary">{{ $t('monitoring.metricsDetailsView.errorRate') }}</div>
          <div
            :class="[
              'text-3xl font-bold',
              errorRateClass(performanceOverview.error_rate)
            ]"
          >
            {{ performanceOverview.error_rate.toFixed(2) }}%
          </div>
        </div>
      </div>
    </div>

    <!-- NPU Metrics Panel (conditional) -->
    <div v-if="showNPUMetrics && npuFleetMetrics" class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
      <h3 class="text-lg font-semibold text-autobot-text-primary mb-4">{{ $t('monitoring.metricsDetailsView.nPUFleetMetrics') }}</h3>
      <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-6">
        <div class="space-y-2">
          <div class="text-sm font-medium text-autobot-text-tertiary">{{ $t('monitoring.metricsDetailsView.nPUNodes') }}</div>
          <div class="text-3xl font-bold text-autobot-text-primary">
            {{ npuFleetMetrics.online_nodes }}/{{ npuFleetMetrics.total_nodes }}
          </div>
          <div class="text-xs text-autobot-text-secondary">{{ $t('monitoring.metricsDetailsView.online') }}</div>
        </div>
        <div class="space-y-2">
          <div class="text-sm font-medium text-autobot-text-tertiary">{{ $t('fleet.nPUPerformanceMetrics.avgLatencyMs') }}</div>
          <div class="text-3xl font-bold text-autobot-text-primary">
            {{ shown(npuFleetMetrics.avg_latency_ms, 1) }}
          </div>
        </div>
        <div class="space-y-2">
          <div class="text-sm font-medium text-autobot-text-tertiary">{{ $t('monitoring.metricsDetailsView.avgUtilization') }}</div>
          <div class="text-3xl font-bold text-autobot-primary">
            {{ shown(npuFleetMetrics.avg_utilization, 1, '%') }}
          </div>
        </div>
        <div class="space-y-2">
          <div class="text-sm font-medium text-autobot-text-tertiary">{{ $t('monitoring.metricsDetailsView.totalInferences') }}</div>
          <div class="text-3xl font-bold text-autobot-text-primary">
            {{ shown(npuFleetMetrics.total_inference_count) }}
          </div>
        </div>
      </div>
    </div>

    <!-- Loading State -->
    <div v-if="isLoading && !fleetMetrics" class="flex items-center justify-center py-12">
      <div class="text-center">
        <div class="animate-spin rounded-full h-12 w-12 border-b-2 border-autobot-primary mx-auto"></div>
        <p class="text-autobot-text-tertiary mt-4">{{ $t('monitoring.metricsDetailsView.loadingMetrics') }}</p>
      </div>
    </div>
  </div>
</template>
