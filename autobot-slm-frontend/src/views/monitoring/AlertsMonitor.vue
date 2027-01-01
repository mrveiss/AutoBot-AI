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
import { PollingPausedAlert, createLogger, createDateFormatter, createRecencyFormatter, Icon, type IconName, EmptyState } from '@autobot/ui'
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

function getSeverityIcon(severity: string): IconName {
  switch (severity) {
    case 'critical':
    case 'high':
      return 'exclamation-triangle'
    case 'warning':
      return 'exclamation-circle'
    case 'info':
    default:
      return 'info-circle'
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
    default: return 'bg-autobot-pill-idle-bg text-autobot-pill-idle-fg'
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
          <Icon name="trash" size="sm" />{{ $t('monitoring.alertsMonitor.clearAllValue0', { value0: alertCounts.total }) }}</button>
        <button
          @click="refreshPoller.start('')"
          :disabled="isLoading"
          class="px-4 py-2 text-sm font-medium text-autobot-text-secondary bg-autobot-bg-secondary border border-autobot-border-strong rounded-lg hover:bg-autobot-bg-hover disabled:opacity-50 flex items-center gap-2"
        >
          <Icon name="refresh" size="sm" :spin="isLoading" />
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
              <Icon :name="getSeverityIcon(alert.severity)" class="shrink-0 mt-0.5" />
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

        <EmptyState v-if="filteredAlerts.length === 0">
          <template #icon><Icon name="check-circle" size="2xl" /></template>
          <template #description>
            {{ $t('monitoring.alertsMonitor.noActiveAlerts') }}
          </template>
        </EmptyState>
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
      <EmptyState v-else-if="sortedRecommendations.length === 0">
        <template #icon><Icon name="lightbulb" size="2xl" /></template>
        <template #description>
          {{ $t('monitoring.alertsMonitor.noRecommendationsAtThis') }}
        </template>
      </EmptyState>
    </div>
  </div>
</template>
