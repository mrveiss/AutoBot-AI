<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * FleetSummary - Fleet health statistics cards.
 *
 * Issue #754: Added ARIA roles, region landmark, descriptive labels.
 */

import { Icon } from '@autobot/ui'
import { computed } from 'vue'
import { useFleetStore } from '@/stores/fleet'

const fleetStore = useFleetStore()
const summary = computed(() => fleetStore.fleetSummary)

const stats = computed(() => [
  {
    label: 'Total Nodes',
    value: summary.value.total_nodes,
    icon: 'server' as const,
    color: 'text-autobot-text-secondary',
    bgColor: 'bg-autobot-bg-tertiary',
  },
  {
    label: 'Healthy',
    value: summary.value.healthy_nodes,
    icon: 'check-circle' as const,
    color: 'text-autobot-success',
    bgColor: 'bg-autobot-pill-ok-bg',
  },
  {
    label: 'Degraded',
    value: summary.value.degraded_nodes,
    icon: 'exclamation-triangle' as const,
    color: 'text-autobot-warning',
    bgColor: 'bg-autobot-pill-warn-bg',
  },
  {
    label: 'Unhealthy',
    value: summary.value.unhealthy_nodes,
    icon: 'times-circle' as const,
    color: 'text-autobot-pill-bad-fg',
    bgColor: 'bg-autobot-pill-bad-bg',
  },
  {
    label: 'Need Updates',
    value: fleetStore.nodesNeedingUpdates,
    icon: 'download' as const,
    color: 'text-autobot-warning',
    bgColor: 'bg-autobot-pill-warn-bg',
  },
])
</script>

<template>
  <div
    class="grid grid-cols-2 md:grid-cols-5 gap-4"
    role="region"
    :aria-label="$t('fleet.fleetSummary.fleetHealthSummary')"
  >
    <div
      v-for="stat in stats"
      :key="stat.label"
      class="card p-4"
      :aria-label="`${stat.label}: ${stat.value}`"
    >
      <div class="flex items-center gap-3">
        <div :class="['flex p-2 rounded-lg', stat.bgColor]" aria-hidden="true">
          <Icon :name="stat.icon" :class="stat.color" />
        </div>
        <div>
          <p class="text-2xl font-bold text-autobot-text-primary">{{ stat.value }}</p>
          <p class="text-sm text-autobot-text-tertiary">{{ stat.label }}</p>
        </div>
      </div>
    </div>
  </div>
</template>
