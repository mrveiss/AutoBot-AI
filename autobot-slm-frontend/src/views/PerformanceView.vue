<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * PerformanceView - Layout wrapper for performance monitoring subsections
 *
 * Provides navigation tabs for performance sub-routes and displays
 * the active sub-view via router-view.
 * Issue #752 - Comprehensive performance monitoring.
 *
 * Issue #754: Added ARIA tablist/tab roles, aria-selected,
 * accessible status indicators and labels.
 */

import { Icon } from '@autobot/ui'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import TabbedRouteLayout from '@/components/common/TabbedRouteLayout.vue'
import { usePerformanceMonitoring } from '@/composables/usePerformanceMonitoring'
import { providePerformanceMonitoring } from '@/composables/monitoringPollContext'

const { t } = useI18n()

// #19851: this layout owns the route's one performance poll; child routes read it
const performance = usePerformanceMonitoring({
  autoFetch: true,
  pollInterval: 30000,
})
providePerformanceMonitoring(performance)
const { overview, loading, poller } = performance

// Navigation tabs for performance sub-routes (Issue #752)
const tabs = computed(() => [
  {
    id: 'overview',
    label: t('performanceView.tabs.overview'),
    path: '/monitoring/performance/overview',
    icon: 'home' as const,
  },
  {
    id: 'traces',
    label: t('performanceView.tabs.traces'),
    path: '/monitoring/performance/traces',
    icon: 'bolt' as const,
  },
  {
    id: 'slos',
    label: t('performanceView.tabs.slos'),
    path: '/monitoring/performance/slos',
    icon: 'check-circle' as const,
  },
  {
    id: 'alerts',
    label: t('performanceView.tabs.alertRules'),
    path: '/monitoring/performance/alerts',
    icon: 'bell' as const,
  },
])

// #22160: without traces there is nothing to average, so the answer's 0 is not a figure.
const measured = computed(() => (overview.value?.total_traces ? overview.value : null))
const avgLatency = computed(() => measured.value?.avg_latency_ms ?? null)
const errorRate = computed(() => measured.value?.error_rate_percent ?? null)
const sloCompliance = computed(() => overview.value?.slo_compliance_percent ?? null)

function errorRateColor(): string {
  const pct = errorRate.value
  if (pct === null) return 'text-autobot-text-secondary'
  if (pct > 5) return 'text-autobot-error'
  return pct > 1 ? 'text-autobot-warning' : 'text-autobot-success'
}

/**
 * Determine health color class from SLO compliance.
 */
function complianceColor(): string {
  const pct = sloCompliance.value
  if (pct === null) return 'text-autobot-text-secondary'
  if (pct >= 99) return 'text-autobot-success'
  if (pct >= 95) return 'text-autobot-warning'
  return 'text-autobot-error'
}
</script>

<template>
  <TabbedRouteLayout
    :title="t('performanceView.performance')"
    :tabs-label="t('performanceView.performanceSections')"
    :tabs="tabs"
    default-tab="overview"
    nested
    :poller="poller"
  >
    <template #header-end>
      <!-- Quick Stats Bar -->
      <div class="flex items-center gap-6 text-sm" role="status" :aria-label="$t('performanceView.performanceSummary')">
        <div class="flex items-center gap-2 text-autobot-text-secondary">
          <span class="text-autobot-text-tertiary">{{ $t('performanceView.avgLatency') }}</span>
          <span class="font-semibold">
            {{ avgLatency === null ? $t('performanceView.noData') : `${avgLatency.toFixed(1)}ms` }}
          </span>
        </div>
        <div class="flex items-center gap-2 text-autobot-text-secondary">
          <span class="text-autobot-text-tertiary">{{ $t('performanceView.errorRate') }}</span>
          <span :class="['font-semibold', errorRateColor()]">
            {{ errorRate === null ? $t('performanceView.noData') : `${errorRate.toFixed(2)}%` }}
          </span>
        </div>
        <div class="flex items-center gap-2 text-autobot-text-secondary">
          <span class="text-autobot-text-tertiary">{{ $t('performanceView.sLOCompliance') }}</span>
          <span :class="['font-semibold', complianceColor()]">
            {{ sloCompliance === null ? $t('performanceView.noData') : `${sloCompliance.toFixed(1)}%` }}
          </span>
        </div>
        <button
          @click="poller.start('')"
          :disabled="loading"
          class="p-1.5 text-autobot-text-tertiary hover:text-autobot-text-secondary rounded-sm transition-colors flex"
          :aria-label="$t('performanceView.refreshPerformanceData')"
        >
          <Icon name="refresh" size="sm" :spin="loading" />
        </button>
      </div>
    </template>
  </TabbedRouteLayout>
</template>
