<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * NodeHealthCard - Node status summary card (Issue #850 Phase 2)
 *
 * Displays node health with service counts and status indicators.
 * Used across orchestration views for consistent node status display.
 */

import { BaseSpinner, Icon } from '@autobot/ui'
import type { NodeStatus } from '@/types/slm'

interface Props {
  nodeId: string
  hostname: string
  ipAddress?: string
  status: NodeStatus
  runningCount: number
  stoppedCount: number
  failedCount: number
  totalServices: number
  isExpanded?: boolean
  showExpandIcon?: boolean
  showRestartButton?: boolean
  isRestartingAll?: boolean
  restartProgress?: { total: number; completed: number } | null
}

withDefaults(defineProps<Props>(), {
  ipAddress: '',
  isExpanded: false,
  showExpandIcon: true,
  showRestartButton: false,
  isRestartingAll: false,
  restartProgress: null,
})

const emit = defineEmits<{
  toggle: [nodeId: string]
  restartAll: [nodeId: string, hostname: string]
}>()

</script>

<template>
  <button
    @click="emit('toggle', nodeId)"
    class="w-full flex items-center justify-between p-4 hover:bg-autobot-bg-hover transition-colors"
    :class="{ 'cursor-default': !showExpandIcon }"
  >
    <div class="flex items-center gap-4">
      <!-- Expand/Collapse Icon -->
      <Icon v-if="showExpandIcon" name="chevron-right" class="text-autobot-text-tertiary transition-transform" :class="isExpanded ? 'rotate-90' : ''" />

      <!-- Node Info -->
      <div class="text-left">
        <div class="flex items-center gap-2">
          <span class="font-semibold text-autobot-text-primary">{{ hostname }}</span>
          <span v-if="ipAddress" class="text-sm text-autobot-text-tertiary">({{ ipAddress }})</span>
        </div>
        <div class="text-sm text-autobot-text-tertiary">{{ $t('orchestration.nodeHealthCard.value0ServicePlural', { value0: totalServices, plural: totalServices !== 1 ? 's' : '' }) }}</div>
      </div>
    </div>

    <!-- Status Summary and Actions -->
    <div class="flex items-center gap-4">
      <!-- Running Count -->
      <div v-if="runningCount > 0" class="flex items-center gap-1.5 text-sm">
        <span class="w-2 h-2 rounded-full bg-autobot-dot-ok"></span>
        <span class="text-autobot-success">{{ runningCount }}</span>
      </div>

      <!-- Stopped Count -->
      <div v-if="stoppedCount > 0" class="flex items-center gap-1.5 text-sm">
        <span class="w-2 h-2 rounded-full bg-autobot-dot-idle"></span>
        <span class="text-autobot-text-tertiary">{{ stoppedCount }}</span>
      </div>

      <!-- Failed Count -->
      <div v-if="failedCount > 0" class="flex items-center gap-1.5 text-sm">
        <span class="w-2 h-2 rounded-full bg-autobot-dot-bad"></span>
        <span class="text-autobot-error">{{ failedCount }}</span>
      </div>

      <!-- Restart All Button -->
      <button
        v-if="showRestartButton"
        @click.stop="emit('restartAll', nodeId, hostname)"
        :disabled="isRestartingAll"
        class="px-2.5 py-1 text-xs font-medium text-autobot-warning bg-autobot-warning-bg border border-autobot-warning-light rounded-sm hover:bg-autobot-pill-warn-bg disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-1"
        :title="$t('orchestration.nodeHealthCard.restartAllServicesOnThisNode')"
      >
        <BaseSpinner v-if="isRestartingAll" size="sm" />
        <Icon v-else name="refresh" size="sm" />
        <span v-if="isRestartingAll && restartProgress">
          {{ restartProgress.completed }}/{{ restartProgress.total }}
        </span>
        <span v-else>{{ $t('orchestration.nodeHealthCard.restartAll') }}</span>
      </button>
    </div>
  </button>
</template>
