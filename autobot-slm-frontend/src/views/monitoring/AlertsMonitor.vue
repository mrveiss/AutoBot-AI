<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * AlertsMonitor - System alerts and recommendations dashboard
 *
 * Displays active alerts, performance warnings, and optimization recommendations.
 */

import { MONITORING_POLL_INTERVAL_MS } from '@/constants/monitoring'
import { ref, computed, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { PollingPausedAlert, createLogger, createDateFormatter, createRecencyFormatter } from '@autobot/ui'
import { throwUnlessLoaded, useDashboardPoller } from '@/composables/useDashboardPoller'
import { useFleetMetrics } from '@/composables/useFleetMetrics'
import { slmApiClient } from '@/utils/ApiClient'
import { errorText } from '@/utils/errorText'

const logger = createLogger('AlertsMonitor')

const {
  alerts,
  recommendations,
  fetchAlerts,
  fetchRecommendations,
  isLoading,
} = useFleetMetrics({ autoFetch: false, pollInterval: 0 })

const { t, locale } = useI18n()

const isClearing = ref(false)
const clearError = ref<string | null>(null)

// State
const activeTab = ref<'alerts' | 'recommendations'>('alerts')
const severityFilter = ref<string>('all')
const acknowledgedAlerts = ref<Set<number>>(new Set())

const REFRESH_INTERVAL_MS = MONITORING_POLL_INTERVAL_MS

// Severity levels
const severityLevels = ['all', 'critical', 'high', 'warning', 'info']

// Filtered alerts
const filteredAlerts = computed(() => {
  const alertList = alerts.value?.alerts ?? []
  if (severityFilter.value === 'all') return alertList
  return alertList.filter(a => a.severity === severityFilter.value)
})

// Alert counts by severity
const alertCounts = computed(() => {
  const alertList = alerts.value?.alerts ?? []
  return {
    total: alertList.length,
    critical: alertList.filter(a => a.severity === 'critical').length,
    high: alertList.filter(a => a.severity === 'high').length,
    warning: alertList.filter(a => a.severity === 'warning').length,
    info: alertList.filter(a => a.severity === 'info').length,
  }
})

// Recommendations by priority
const sortedRecommendations = computed(() => {
  const recs = recommendations.value ?? []
  const priorityOrder = { high: 0, medium: 1, low: 2 }
  return [...recs].sort((a, b) => priorityOrder[a.priority] - priorityOrder[b.priority])
})

function getSeverityClass(severity: string): string {
  switch (severity) {
    case 'critical': return 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg border-autobot-error-light'
    case 'high': return 'bg-autobot-pill-warn-bg text-autobot-pill-warn-fg border-autobot-warning-light'
    case 'warning': return 'bg-autobot-pill-warn-bg text-autobot-pill-warn-fg border-autobot-warning-light'
    case 'info': return 'bg-autobot-pill-info-bg text-autobot-pill-info-fg border-autobot-primary-light'
    default: return 'bg-autobot-bg-tertiary text-autobot-text-primary border-autobot-border'
  }
}

function getSeverityIcon(severity: string): string {
  switch (severity) {
    case 'critical':
    case 'high':
      return 'M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z'
    case 'warning':
      return 'M12 8v4m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z'
    case 'info':
    default:
      return 'M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z'
  }
}

function getPriorityClass(priority: string): string {
  switch (priority) {
    case 'high': return 'bg-autobot-error-bg border-autobot-error-light'
    case 'medium': return 'bg-autobot-warning-bg border-autobot-warning-light'
    case 'low': return 'bg-autobot-success-bg border-autobot-success-light'
    default: return 'bg-autobot-bg-secondary border-autobot-border'
  }
}

function getPriorityBadgeClass(priority: string): string {
  switch (priority) {
    case 'high': return 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg'
    case 'medium': return 'bg-autobot-pill-warn-bg text-autobot-pill-warn-fg'
    case 'low': return 'bg-autobot-pill-ok-bg text-autobot-pill-ok-fg'
    default: return 'bg-autobot-bg-tertiary text-autobot-text-secondary'
  }
}

// ts is already in milliseconds (from Date.now() / .getTime())
const formatTimestamp = createRecencyFormatter({
  locale: () => locale.value,
  style: 'narrow',
  maxUnit: 'day',
  olderThanMs: 86_400_000,
  older: createDateFormatter({ locale: () => locale.value, kind: 'date' }),
})

function acknowledgeAlert(index: number) {
  acknowledgedAlerts.value.add(index)
}

function isAcknowledged(index: number): boolean {
  return acknowledgedAlerts.value.has(index)
}

async function clearAlerts() {
  if (!confirm('Clear all active alerts? This cannot be undone.')) return
  isClearing.value = true
  clearError.value = null
  try {
    // The bearer was built from `authStore.token`, a ref seeded from storage
    // once at store construction, so a token that landed later left this
    // DESTRUCTIVE call with no credential; the client re-reads storage per
    // request. It also supplies the base URL, a timeout and 401 handling.
    //
    // BEHAVIOUR CHANGE, deliberate: the previous `await fetch(...)` discarded
    // its Response entirely, so a rejected clear (401/403/500) reported
    // NOTHING — `refresh()` just re-rendered the same alerts and the operator
    // was left to infer that the destructive action they had confirmed had
    // silently done nothing. `delete()` rejects, and this catch surfaces it
    // rather than letting it escape as an unhandled rejection.
    await slmApiClient.delete('/monitoring/alerts')
    await refresh()
  } catch (e) {
    logger.error('Failed to clear alerts:', e)
    clearError.value = errorText(e)
  } finally {
    isClearing.value = false
  }
}

async function refresh() {
  await Promise.all([fetchAlerts(), fetchRecommendations()])
}

// #19482: the shared dashboard policy (stop on unmount and after repeated failures, paused alert)
const refreshPoller = useDashboardPoller(async () => {
  const [alertsLoaded] = await Promise.all([fetchAlerts(), fetchRecommendations()])
  throwUnlessLoaded(alertsLoaded)
}, REFRESH_INTERVAL_MS)

onMounted(() => refreshPoller.start(''))
</script>

<template>
  <div class="p-6">
    <PollingPausedAlert :poller="refreshPoller" :message="t('common.polling.paused')" :retry-label="t('common.polling.retry')" class="mb-6" @retry="refreshPoller.start('')" />
    <!-- Header -->
    <div class="flex items-center justify-between mb-6">
      <h2 class="text-xl font-bold text-autobot-text-primary">{{ $t('monitoring.alertsMonitor.alertsRecommendations') }}</h2>
      <div class="flex gap-2">
        <button
          v-if="alertCounts.total > 0"
          @click="clearAlerts"
          :disabled="isClearing"
          class="px-4 py-2 text-sm font-medium text-autobot-pill-bad-fg bg-autobot-pill-bad-bg border border-autobot-error-light rounded-lg hover:bg-autobot-error-bg disabled:opacity-50 flex items-center gap-2"
        >
          <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
          </svg>{{ $t('monitoring.alertsMonitor.clearAllValue0', { value0: alertCounts.total }) }}</button>
        <button
          @click="refreshPoller.start('')"
          :disabled="isLoading"
          class="px-4 py-2 text-sm font-medium text-autobot-text-secondary bg-autobot-bg-secondary border border-autobot-border-strong rounded-lg hover:bg-autobot-bg-hover disabled:opacity-50 flex items-center gap-2"
        >
          <svg
            class="w-4 h-4"
            :class="{ 'animate-spin': isLoading }"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
          </svg>
          {{ $t('monitoring.alertsMonitor.refresh') }}
        </button>
      </div>
    </div>

    <!-- Clear failure — a discarded DELETE response used to report nothing -->
    <div
      v-if="clearError"
      role="alert"
      data-testid="clear-alerts-error"
      class="mb-6 rounded-lg border border-autobot-error-light bg-autobot-pill-bad-bg px-4 py-3 text-sm text-autobot-pill-bad-fg"
    >
      {{ $t('monitoring.alertsMonitor.clearFailed', { message: clearError }) }}
    </div>

    <!-- Summary Cards -->
    <div class="grid grid-cols-2 md:grid-cols-5 gap-4 mb-6">
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-4">
        <p class="text-sm text-autobot-text-tertiary">{{ $t('monitoring.alertsMonitor.totalAlerts') }}</p>
        <p class="text-2xl font-bold text-autobot-text-primary">{{ alertCounts.total }}</p>
      </div>
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-error-light p-4">
        <p class="text-sm text-autobot-error">{{ $t('monitoring.alertsMonitor.critical') }}</p>
        <p class="bg-autobot-pill-bad-bg px-2 rounded-sm w-fit text-2xl font-bold text-autobot-pill-bad-fg">{{ alertCounts.critical }}</p>
      </div>
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-warning-light p-4">
        <p class="text-sm text-autobot-warning">{{ $t('monitoring.alertsMonitor.high') }}</p>
        <p class="bg-autobot-pill-warn-bg px-2 rounded-sm w-fit text-2xl font-bold text-autobot-pill-warn-fg">{{ alertCounts.high }}</p>
      </div>
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-warning-light p-4">
        <p class="text-sm text-autobot-warning">{{ $t('monitoring.alertsMonitor.warning') }}</p>
        <p class="bg-autobot-pill-warn-bg px-2 rounded-sm w-fit text-2xl font-bold text-autobot-pill-warn-fg">{{ alertCounts.warning }}</p>
      </div>
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-primary-light p-4">
        <p class="text-sm text-autobot-text-link">{{ $t('monitoring.alertsMonitor.info') }}</p>
        <p class="bg-autobot-pill-info-bg px-2 rounded-sm w-fit text-2xl font-bold text-autobot-pill-info-fg">{{ alertCounts.info }}</p>
      </div>
    </div>

    <!-- Tabs -->
    <div class="flex gap-2 mb-4">
      <button
        @click="activeTab = 'alerts'"
        :class="[
          'px-4 py-2 text-sm font-medium rounded-lg transition-colors',
          activeTab === 'alerts'
            ? 'bg-autobot-ink text-autobot-on-ink'
            : 'bg-autobot-bg-tertiary text-autobot-text-secondary hover:bg-autobot-bg-active'
        ]"
      >{{ $t('monitoring.alertsMonitor.activeAlertsValue0', { value0: alertCounts.total }) }}</button>
      <button
        @click="activeTab = 'recommendations'"
        :class="[
          'px-4 py-2 text-sm font-medium rounded-lg transition-colors',
          activeTab === 'recommendations'
            ? 'bg-autobot-ink text-autobot-on-ink'
            : 'bg-autobot-bg-tertiary text-autobot-text-secondary hover:bg-autobot-bg-active'
        ]"
      >{{ $t('monitoring.alertsMonitor.recommendationsValue0', { value0: recommendations?.length ?? 0 }) }}</button>
    </div>

    <!-- Alerts Tab -->
    <div v-if="activeTab === 'alerts'" class="space-y-4">
      <!-- Severity Filter -->
      <div class="flex items-center gap-2">
        <label class="text-sm text-autobot-text-secondary">{{ $t('monitoring.alertsMonitor.filterBySeverity') }}</label>
        <select
          v-model="severityFilter"
          class="px-3 py-2 text-sm border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
        >
          <option v-for="level in severityLevels" :key="level" :value="level">
            {{ level === 'all' ? $t('monitoring.alertsMonitor.allSeverities') : level.charAt(0).toUpperCase() + level.slice(1) }}
          </option>
        </select>
      </div>

      <!-- Alert List -->
      <div class="space-y-3">
        <div
          v-for="(alert, index) in filteredAlerts"
          :key="index"
          :class="[
            'rounded-lg border p-4 transition-opacity',
            getSeverityClass(alert.severity),
            { 'opacity-50': isAcknowledged(index) }
          ]"
        >
          <div class="flex items-start justify-between">
            <div class="flex items-start gap-3">
              <svg class="w-5 h-5 shrink-0 mt-0.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" :d="getSeverityIcon(alert.severity)" />
              </svg>
              <div>
                <div class="flex items-center gap-2">
                  <span class="text-xs font-medium uppercase">{{ alert.category }}</span>
                  <span class="text-xs">{{ formatTimestamp(alert.timestamp) }}</span>
                </div>
                <p class="font-medium mt-1">{{ alert.message }}</p>
                <p class="text-sm mt-1 opacity-80">{{ alert.recommendation }}</p>
              </div>
            </div>
            <button
              v-if="!isAcknowledged(index)"
              @click="acknowledgeAlert(index)"
              class="px-3 py-1 text-xs font-medium bg-autobot-bg-secondary/50 rounded-sm hover:bg-autobot-bg-secondary/75 transition-colors"
            >
              {{ $t('monitoring.alertsMonitor.acknowledge') }}
            </button>
            <span v-else class="px-3 py-1 text-xs font-medium bg-autobot-bg-secondary/30 rounded-sm">
              {{ $t('monitoring.alertsMonitor.acknowledged') }}
            </span>
          </div>
        </div>

        <div v-if="filteredAlerts.length === 0" class="text-center py-8 text-autobot-text-tertiary">
          <svg class="w-12 h-12 mx-auto mb-3 text-autobot-text-tertiary" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
          </svg>
          <p>{{ $t('monitoring.alertsMonitor.noActiveAlerts') }}</p>
        </div>
      </div>
    </div>

    <!-- Recommendations Tab -->
    <div v-if="activeTab === 'recommendations'" class="space-y-3">
      <div
        v-for="(rec, index) in sortedRecommendations"
        :key="index"
        :class="['rounded-lg border p-4', getPriorityClass(rec.priority)]"
      >
        <div class="flex items-start justify-between">
          <div class="flex-1">
            <div class="flex items-center gap-2 mb-2">
              <span :class="['px-2 py-0.5 text-xs font-medium rounded-sm', getPriorityBadgeClass(rec.priority)]">
                {{ rec.priority.toUpperCase() }}
              </span>
              <span class="text-xs text-autobot-text-tertiary">{{ rec.category }}</span>
            </div>
            <p class="font-medium text-autobot-text-primary">{{ rec.recommendation }}</p>
            <p class="text-sm text-autobot-text-secondary mt-1">{{ rec.action }}</p>
            <p class="text-sm text-autobot-success mt-2">
              <span class="font-medium">{{ $t('monitoring.alertsMonitor.expectedImprovement') }}</span> {{ rec.expected_improvement }}
            </p>
          </div>
        </div>
      </div>

      <div v-if="recommendations === null" class="text-center py-8 text-autobot-text-tertiary">
        <p>{{ $t('monitoring.alertsMonitor.recommendationsUnavailable') }}</p>
      </div>
      <div v-else-if="sortedRecommendations.length === 0" class="text-center py-8 text-autobot-text-tertiary">
        <svg class="w-12 h-12 mx-auto mb-3 text-autobot-text-tertiary" fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9.663 17h4.673M12 3v1m6.364 1.636l-.707.707M21 12h-1M4 12H3m3.343-5.657l-.707-.707m2.828 9.9a5 5 0 117.072 0l-.548.547A3.374 3.374 0 0014 18.469V19a2 2 0 11-4 0v-.531c0-.895-.356-1.754-.988-2.386l-.548-.547z" />
        </svg>
        <p>{{ $t('monitoring.alertsMonitor.noRecommendationsAtThis') }}</p>
      </div>
    </div>
  </div>
</template>
