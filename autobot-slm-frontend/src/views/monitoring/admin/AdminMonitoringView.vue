// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

<script setup lang="ts">
import { BaseAlert, PollingPausedAlert, createLogger, formatUptime } from '@autobot/ui'

const logger = createLogger('AdminMonitoringView')
/**
 * AdminMonitoringView - Admin Monitoring Dashboard
 *
 * Provides monitoring access to the main AutoBot backend systems.
 * Migrated from main AutoBot frontend - Issue #729.
 */

import { ref, computed, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { throwUnlessLoaded, useDashboardPoller } from '@/composables/useDashboardPoller'
import { useAutobotApi, type SystemHealthReport } from '@/composables/useAutobotApi'
import { formatFleetDateTime } from '@/composables/useTimezone'

const api = useAutobotApi()
const { t } = useI18n()

// State
const loading = ref(false)
const error = ref<string | null>(null)
const autoRefresh = ref(true)
const refreshInterval = 30

interface ErrorStat {
  level: string
  count: number
}

interface ErrorStats {
  total_errors: number
  last_24h: number
  by_level: ErrorStat[]
  resolved_count: number
}

interface MetricSummary {
  name: string
  value: string | number
  status: 'good' | 'warning' | 'critical'
  trend?: 'up' | 'down' | 'stable'
}

const systemHealth = ref<SystemHealthReport | null>(null)
const errorStats = ref<ErrorStats | null>(null)
interface MonitoringError {
  id: string
  level: string
  message: string
  timestamp: string
  resolved: boolean
}

const recentErrors = ref<MonitoringError[]>([])
const metrics = ref<MetricSummary[]>([])


// Computed
const healthStatus = computed(() => {
  if (!systemHealth.value) return 'unknown'
  return systemHealth.value.status
})

// The backend's probe vocabulary (#6909): ok / degraded / down
const healthStatusClass = computed(() => {
  switch (healthStatus.value) {
    case 'ok': return 'bg-autobot-pill-ok-bg border-autobot-success text-autobot-pill-ok-fg'
    case 'degraded': return 'bg-autobot-pill-warn-bg border-autobot-warning text-autobot-pill-warn-fg'
    case 'down': return 'bg-autobot-pill-bad-bg border-autobot-error text-autobot-pill-bad-fg'
    default: return 'bg-autobot-bg-tertiary border-autobot-border-strong text-autobot-text-primary'
  }
})

const healthIcon = computed(() => {
  switch (healthStatus.value) {
    case 'ok': return 'text-autobot-success'
    case 'degraded': return 'text-autobot-warning'
    case 'down': return 'text-autobot-error'
    default: return 'text-autobot-text-secondary'
  }
})

// /system/health/detailed lists each service as healthy or unhealthy
function serviceBadgeClass(status: string): string {
  switch (status) {
    case 'healthy': return 'bg-autobot-pill-ok-bg text-autobot-pill-ok-fg'
    case 'unhealthy': return 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg'
    default: return 'bg-autobot-bg-tertiary text-autobot-text-primary'
  }
}

// Methods

function getErrorLevelClass(level: string): string {
  switch (level.toLowerCase()) {
    case 'error': return 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg'
    case 'warning': return 'bg-autobot-pill-warn-bg text-autobot-pill-warn-fg'
    case 'info': return 'bg-autobot-pill-info-bg text-autobot-pill-info-fg'
    default: return 'bg-autobot-bg-tertiary text-autobot-text-primary'
  }
}

async function loadSystemHealth(): Promise<boolean> {
  try {
    const data = await api.getSystemHealth()
    systemHealth.value = data
    return true
  } catch (e) {
    logger.error('Failed to load system health:', e)
    // A failed read says nothing about the backend now, so drop the last report
    systemHealth.value = null
    return false
  }
}

async function loadErrorStats(): Promise<boolean> {
  try {
    const data = await api.getErrorStatistics()
    errorStats.value = data
    return true
  } catch (e) {
    logger.error('Failed to load error stats:', e)
    return false
  }
}

async function loadRecentErrors(): Promise<boolean> {
  try {
    const data = await api.getRecentErrors(10)
    recentErrors.value = data.errors || []
    return true
  } catch (e) {
    logger.error('Failed to load recent errors:', e)
    return false
  }
}

async function loadMetrics(): Promise<boolean> {
  try {
    const data = await api.getMetricsSummary()
    metrics.value = data.metrics || []
    return true
  } catch (e) {
    logger.error('Failed to load metrics:', e)
    return false
  }
}

/** Resolves false when every read failed, so the poller counts the tick as a failure (#19482). */
async function refreshAllData(): Promise<boolean> {
  loading.value = true
  error.value = null

  try {
    const results = await Promise.all([
      loadSystemHealth(),
      loadErrorStats(),
      loadRecentErrors(),
      loadMetrics()
    ])
    return results.some(Boolean)
  } catch (e) {
    error.value = e instanceof Error ? e.message : 'Failed to load data'
    return false
  } finally {
    loading.value = false
  }
}

// #19482: the shared dashboard policy (stop on unmount and after repeated failures, paused alert)
const refreshPoller = useDashboardPoller(async () => {
  throwUnlessLoaded(await refreshAllData())
}, refreshInterval * 1000)

function toggleAutoRefresh(): void {
  if (autoRefresh.value) {
    refreshPoller.start('')
  } else {
    refreshPoller.stop()
  }
}

/** Refresh and Retry: restart the poller (also a paused one); with auto-refresh off it is a one-off read. */
function restartRefresh(): void {
  if (autoRefresh.value) refreshPoller.start('')
  else void refreshAllData()
}

onMounted(() => restartRefresh())
</script>

<template>
  <div class="p-6">
    <PollingPausedAlert :poller="refreshPoller" :message="t('common.polling.paused')" :retry-label="t('common.polling.retry')" class="mb-6" @retry="refreshPoller.start('')" />
    <!-- Header -->
    <div class="flex items-center justify-between mb-6">
      <div class="flex items-center gap-3">
        <div class="p-2 bg-autobot-pill-warn-bg rounded-lg">
          <svg class="w-6 h-6 text-autobot-warning" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 19v-6a2 2 0 00-2-2H5a2 2 0 00-2 2v6a2 2 0 002 2h2a2 2 0 002-2zm0 0V9a2 2 0 012-2h2a2 2 0 012 2v10m-6 0a2 2 0 002 2h2a2 2 0 002-2m0 0V5a2 2 0 012-2h2a2 2 0 012 2v14a2 2 0 01-2 2h-2a2 2 0 01-2-2z" />
          </svg>
        </div>
        <div>
          <h1 class="text-2xl font-bold text-autobot-text-primary">{{ $t('monitoring.admin.adminMonitoringView.adminMonitoring') }}</h1>
          <p class="text-sm text-autobot-text-tertiary">{{ $t('monitoring.admin.adminMonitoringView.autoBotSystemHealthAnd') }}</p>
        </div>
      </div>

      <div class="flex items-center gap-4">
        <!-- Auto-refresh toggle -->
        <label class="flex items-center gap-2 text-sm">
          <input type="checkbox" v-model="autoRefresh" @change="toggleAutoRefresh" class="rounded-sm" />
          <span class="text-autobot-text-secondary">{{ $t('monitoring.admin.adminMonitoringView.autoRefreshValue0S', { value0: refreshInterval }) }}</span>
        </label>

        <!-- Refresh button -->
        <button
          @click="restartRefresh"
          :disabled="loading"
          class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors disabled:opacity-50 flex items-center gap-2"
        >
          <svg class="w-4 h-4" :class="{ 'animate-spin': loading }" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
          </svg>
          {{ $t('monitoring.admin.adminMonitoringView.refresh') }}
        </button>
      </div>
    </div>

    <!-- Health Status Bar -->
    <div
      v-if="systemHealth"
      :class="['p-4 rounded-lg border-l-4 mb-6', healthStatusClass]"
    >
      <div class="flex items-center justify-between">
        <div class="flex items-center gap-3">
          <svg :class="['w-6 h-6', healthIcon]" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path v-if="healthStatus === 'ok'" stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
            <path v-else-if="healthStatus === 'degraded'" stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z" />
            <path v-else stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8v4m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
          </svg>
          <span class="font-medium capitalize">{{ $t('monitoring.admin.adminMonitoringView.systemStatusValue0', { value0: healthStatus }) }}</span>
        </div>
        <div class="text-sm text-autobot-text-secondary">{{ $t('monitoring.admin.adminMonitoringView.uptimeValue0', { value0: formatUptime(systemHealth.uptime_seconds ?? 0) }) }}</div>
      </div>
    </div>

    <!-- Error Message -->
    <BaseAlert v-if="error" variant="error" class="mb-6" :message="error" />

    <!-- Stats Grid -->
    <div class="grid grid-cols-1 md:grid-cols-4 gap-4 mb-6">
      <!-- System Resources -->
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
        <div class="flex items-center justify-between mb-2">
          <span class="text-sm text-autobot-text-tertiary">{{ $t('monitoring.admin.adminMonitoringView.cPUUsage') }}</span>
          <span :class="[
            'text-lg font-bold',
            (systemHealth?.cpu_percent ?? 0) > 80 ? 'text-autobot-error' :
            (systemHealth?.cpu_percent ?? 0) > 60 ? 'text-autobot-warning' : 'text-autobot-success'
          ]">
            {{ systemHealth?.cpu_percent?.toFixed(1) ?? '0' }}%
          </span>
        </div>
        <div class="w-full bg-autobot-bg-active rounded-full h-2">
          <div
            class="h-2 rounded-full transition-all"
            :class="[
              (systemHealth?.cpu_percent ?? 0) > 80 ? 'bg-autobot-dot-bad' :
              (systemHealth?.cpu_percent ?? 0) > 60 ? 'bg-autobot-dot-warn' : 'bg-autobot-dot-ok'
            ]"
            :style="{ width: `${systemHealth?.cpu_percent ?? 0}%` }"
          ></div>
        </div>
      </div>

      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
        <div class="flex items-center justify-between mb-2">
          <span class="text-sm text-autobot-text-tertiary">{{ $t('monitoring.admin.adminMonitoringView.memoryUsage') }}</span>
          <span :class="[
            'text-lg font-bold',
            (systemHealth?.memory_percent ?? 0) > 80 ? 'text-autobot-error' :
            (systemHealth?.memory_percent ?? 0) > 60 ? 'text-autobot-warning' : 'text-autobot-success'
          ]">
            {{ systemHealth?.memory_percent?.toFixed(1) ?? '0' }}%
          </span>
        </div>
        <div class="w-full bg-autobot-bg-active rounded-full h-2">
          <div
            class="h-2 rounded-full transition-all"
            :class="[
              (systemHealth?.memory_percent ?? 0) > 80 ? 'bg-autobot-dot-bad' :
              (systemHealth?.memory_percent ?? 0) > 60 ? 'bg-autobot-dot-warn' : 'bg-autobot-dot-ok'
            ]"
            :style="{ width: `${systemHealth?.memory_percent ?? 0}%` }"
          ></div>
        </div>
      </div>

      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
        <div class="flex items-center justify-between mb-2">
          <span class="text-sm text-autobot-text-tertiary">{{ $t('monitoring.admin.adminMonitoringView.diskUsage') }}</span>
          <span :class="[
            'text-lg font-bold',
            (systemHealth?.disk_percent ?? 0) > 90 ? 'text-autobot-error' :
            (systemHealth?.disk_percent ?? 0) > 70 ? 'text-autobot-warning' : 'text-autobot-success'
          ]">
            {{ systemHealth?.disk_percent?.toFixed(1) ?? '0' }}%
          </span>
        </div>
        <div class="w-full bg-autobot-bg-active rounded-full h-2">
          <div
            class="h-2 rounded-full transition-all"
            :class="[
              (systemHealth?.disk_percent ?? 0) > 90 ? 'bg-autobot-dot-bad' :
              (systemHealth?.disk_percent ?? 0) > 70 ? 'bg-autobot-dot-warn' : 'bg-autobot-dot-ok'
            ]"
            :style="{ width: `${systemHealth?.disk_percent ?? 0}%` }"
          ></div>
        </div>
      </div>

      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
        <div class="flex items-center justify-between">
          <div>
            <p class="text-sm text-autobot-text-tertiary">{{ $t('monitoring.admin.adminMonitoringView.totalErrors24h') }}</p>
            <p class="text-2xl font-bold text-autobot-text-primary">{{ errorStats?.last_24h || 0 }}</p>
          </div>
          <div class="p-3 bg-autobot-pill-bad-bg rounded-lg">
            <svg class="w-6 h-6 text-autobot-error" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z" />
            </svg>
          </div>
        </div>
      </div>
    </div>

    <!-- Main Content Grid -->
    <div class="grid grid-cols-1 lg:grid-cols-3 gap-6">
      <!-- Recent Errors -->
      <div class="lg:col-span-2 bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border">
        <div class="px-6 py-4 border-b border-autobot-border">
          <h2 class="text-lg font-semibold text-autobot-text-primary flex items-center gap-2">
            <svg class="w-5 h-5 text-autobot-error" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8v4m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
            </svg>
            {{ $t('monitoring.admin.adminMonitoringView.recentErrors') }}
          </h2>
        </div>
        <div class="p-6">
          <div v-if="recentErrors.length === 0" class="text-center py-8 text-autobot-text-tertiary">
            <svg class="w-12 h-12 mx-auto text-autobot-text-tertiary mb-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
            </svg>
            {{ $t('monitoring.admin.adminMonitoringView.noRecentErrors') }}
          </div>
          <div v-else class="space-y-3">
            <div
              v-for="err in recentErrors"
              :key="err.id"
              class="p-4 bg-autobot-bg-secondary rounded-lg border border-autobot-border"
            >
              <div class="flex items-start justify-between">
                <div class="flex-1">
                  <div class="flex items-center gap-2 mb-1">
                    <span :class="['px-2 py-0.5 text-xs font-medium rounded-sm', getErrorLevelClass(err.level)]">
                      {{ err.level }}
                    </span>
                  </div>
                  <p class="text-sm text-autobot-text-primary font-medium">{{ err.message }}</p>
                  <p class="text-xs text-autobot-text-tertiary mt-1">{{ formatFleetDateTime(err.timestamp) }}</p>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- Error Stats & Services -->
      <div class="space-y-6">
        <!-- Error Breakdown -->
        <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border">
          <div class="px-6 py-4 border-b border-autobot-border">
            <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('monitoring.admin.adminMonitoringView.errorBreakdown') }}</h2>
          </div>
          <div class="p-6">
            <div v-if="errorStats?.by_level?.length" class="space-y-3">
              <div
                v-for="stat in errorStats.by_level"
                :key="stat.level"
                class="flex items-center justify-between"
              >
                <span :class="['px-2 py-1 text-xs font-medium rounded-sm', getErrorLevelClass(stat.level)]">
                  {{ stat.level }}
                </span>
                <span class="font-bold text-autobot-text-primary">{{ stat.count }}</span>
              </div>
            </div>
            <div v-else class="text-center py-4 text-autobot-text-tertiary text-sm">
              {{ $t('monitoring.admin.adminMonitoringView.noErrorDataAvailable') }}
            </div>
          </div>
        </div>

        <!-- Services Status -->
        <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border">
          <div class="px-6 py-4 border-b border-autobot-border">
            <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('monitoring.admin.adminMonitoringView.services') }}</h2>
          </div>
          <div class="p-6">
            <div v-if="systemHealth?.services?.length" class="space-y-2">
              <div
                v-for="service in systemHealth.services"
                :key="service.name"
                class="flex items-center justify-between py-2"
              >
                <span class="text-sm text-autobot-text-secondary">{{ service.name }}</span>
                <span :class="['px-2 py-0.5 text-xs font-medium rounded-full', serviceBadgeClass(service.status)]">
                  {{ service.status }}
                </span>
              </div>
            </div>
            <div v-else class="text-center py-4 text-autobot-text-tertiary text-sm">
              {{ $t('monitoring.admin.adminMonitoringView.noServiceDataAvailable') }}
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
