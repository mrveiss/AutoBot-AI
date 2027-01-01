<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * MonitoringView - Layout wrapper for monitoring subsections
 *
 * Provides navigation tabs for monitoring sub-routes and displays
 * the active sub-view via router-view.
 *
 * Issue #754: Added ARIA tablist/tab roles, aria-selected,
 * status indicators, accessible labels.
 */

import { Icon } from '@autobot/ui'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import TabbedRouteLayout from '@/components/common/TabbedRouteLayout.vue'
import { useFleetStore } from '@/stores/fleet'
import { useAuthStore } from '@/stores/auth'
import { useFleetMetrics } from '@/composables/useFleetMetrics'
import { MONITORING_POLL_INTERVAL_MS } from '@/constants/monitoring'
import { provideFleetMetrics } from '@/composables/monitoringPollContext'

const { t } = useI18n()
const fleetStore = useFleetStore()

// #19851: this layout owns the route's one fleet poll; child routes read it
const fleetMetrics = useFleetMetrics({ autoFetch: true, pollInterval: MONITORING_POLL_INTERVAL_MS })
provideFleetMetrics(fleetMetrics)
const { systemHealth, activeAlertCount, poller } = fleetMetrics

// Navigation tabs for monitoring sub-routes (all SLM monitoring - Issue #729).
// #20631: the whole console is admin only, so every tab carries the flag.
const tabs = [
  { id: 'system', nameKey: 'monitoringView.tabs.system', admin: true, path: '/monitoring/system', icon: 'magic' as const },
  { id: 'logs', nameKey: 'monitoringView.tabs.logs', admin: true, path: '/monitoring/logs', icon: 'file-alt' as const },
  { id: 'dashboards', nameKey: 'monitoringView.tabs.dashboards', admin: true, path: '/monitoring/dashboards', icon: 'chart-bar' as const },
  { id: 'alerts', nameKey: 'monitoringView.tabs.alerts', admin: true, path: '/monitoring/alerts', icon: 'bell' as const },
  { id: 'errors', nameKey: 'monitoringView.tabs.errors', admin: true, path: '/monitoring/errors', icon: 'exclamation-triangle' as const },
  // Migrated from main AutoBot frontend - Issue #729
  { id: 'admin-dashboard', nameKey: 'monitoringView.tabs.backendHealth', admin: true, path: '/monitoring/admin', icon: 'cog' as const },
  // Issue #752: Performance moved from standalone menu into monitoring
  { id: 'performance', nameKey: 'monitoringView.tabs.performance', admin: true, path: '/monitoring/performance', icon: 'bolt' as const },
  // #18391 AC2: the agent ledger across every company
  { id: 'agent-ledger', nameKey: 'monitoringView.tabs.agentLedger', admin: true, path: '/monitoring/agent-ledger', icon: 'clipboard-check' as const },
  // #18278: the system validation report from the main backend
  { id: 'validation', nameKey: 'monitoringView.tabs.validation', admin: true, path: '/monitoring/validation', icon: 'shield-alt' as const },
  // #18277: browser-reported events held by the main backend
  { id: 'rum', nameKey: 'monitoringView.tabs.rum', admin: true, path: '/monitoring/rum', icon: 'eye' as const },
  // #19484: this install's own metrics, read from the main backend
  { id: 'install', nameKey: 'monitoringView.tabs.install', admin: true, path: '/monitoring/install', icon: 'microchip' as const },
  // #12632: what each node's memory keeps, and what the next prune would delete
  { id: 'memory', nameKey: 'monitoringView.tabs.memory', admin: true, path: '/monitoring/memory', icon: 'database' as const },
]

// Admin-only tabs (route meta `admin`) are hidden from everyone else rather than
// shown as a link the router guard then refuses.
const authStore = useAuthStore()
const visibleTabs = computed(() => tabs.filter(t => !t.admin || authStore.isAdmin))

// Tabs as the shared layout takes them (labels resolved here)
const layoutTabs = computed(() => visibleTabs.value.map(tab => ({ ...tab, label: t(tab.nameKey) })))

// Check if there are critical alerts
const hasCriticalAlerts = computed(() => activeAlertCount.value > 0)

function getStatusColor(status: string): string {
  switch (status) {
    case 'healthy': return 'bg-autobot-success'
    case 'degraded': return 'bg-autobot-warning'
    case 'unhealthy':
    case 'critical': return 'bg-autobot-error'
    default: return 'bg-autobot-dot-idle'
  }
}
</script>

<template>
  <TabbedRouteLayout
    :title="t('monitoringView.monitoring')"
    :tabs-label="t('monitoringView.monitoringSections')"
    :tabs="layoutTabs"
    default-tab="system"
    :poller="poller"
  >
    <template #title-extra>
      <div class="flex items-center gap-2" role="status" :aria-label="$t('monitoringView.systemHealthStatusAria', { status: systemHealth })">
        <span
          :class="['w-2.5 h-2.5 rounded-full', getStatusColor(systemHealth)]"
          aria-hidden="true"
        ></span>
        <span class="text-sm text-autobot-text-secondary capitalize">{{ systemHealth }}</span>
      </div>
    </template>

    <template #header-end>
      <!-- Quick Stats -->
      <div class="flex items-center gap-4 text-sm">
        <div class="flex items-center gap-2 text-autobot-text-secondary">
          <Icon name="server" size="sm" />
          <span>{{ $t('monitoringView.countNodes', { count: fleetStore.nodeList.length }) }}</span>
        </div>
        <div v-if="hasCriticalAlerts" class="flex items-center gap-2 text-autobot-error" role="alert">
          <Icon name="exclamation-triangle" size="sm" />
          <span>{{ $t('monitoringView.value0AlertPlural', { value0: activeAlertCount, plural: activeAlertCount !== 1 ? 's' : '' }) }}</span>
        </div>
      </div>
    </template>

    <template #tab-badge="{ tab }">
      <span
        v-if="tab.id === 'alerts' && activeAlertCount > 0"
        class="px-1.5 py-0.5 text-xs font-bold bg-(--color-error-solid) text-(--text-on-error) rounded-full"
        :aria-label="$t('monitoringView.activeAlertsCountAria', { count: activeAlertCount })"
      >
        {{ activeAlertCount }}
      </span>
    </template>
  </TabbedRouteLayout>
</template>
