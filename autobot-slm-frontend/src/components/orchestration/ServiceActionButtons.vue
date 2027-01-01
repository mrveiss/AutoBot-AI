<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * ServiceActionButtons - Service control buttons (Issue #850 Phase 2)
 *
 * Provides start/stop/restart buttons with loading states.
 * Used across orchestration views for consistent service control.
 */

import { BaseSpinner, Icon } from '@autobot/ui'

interface Props {
  serviceName: string
  nodeId: string
  status: 'running' | 'stopped' | 'failed' | 'unknown'
  isActionInProgress?: boolean
  activeAction?: { nodeId: string; serviceName: string; action: string } | null
  size?: 'sm' | 'md'
}

const props = withDefaults(defineProps<Props>(), {
  isActionInProgress: false,
  activeAction: null,
  size: 'md',
})

const emit = defineEmits<{
  start: [nodeId: string, serviceName: string]
  stop: [nodeId: string, serviceName: string]
  restart: [nodeId: string, serviceName: string]
}>()

function isActiveAction(action: string): boolean {
  return (
    props.activeAction?.nodeId === props.nodeId &&
    props.activeAction?.serviceName === props.serviceName &&
    props.activeAction?.action === action
  )
}

const buttonSize = props.size === 'sm' ? 'p-0.5' : 'p-1'
</script>

<template>
  <div class="flex items-center justify-end gap-1">
    <!-- Start Button -->
    <button
      v-if="status !== 'running'"
      @click.stop="emit('start', nodeId, serviceName)"
      :disabled="isActionInProgress"
      :class="`flex ${buttonSize} text-autobot-success hover:bg-autobot-success-bg rounded-sm disabled:opacity-50`"
      :title="$t('orchestration.serviceActionButtons.startService')"
    >
      <BaseSpinner v-if="isActiveAction('start')" size="sm" />
      <Icon v-else name="play-solid" size="sm" filled />
    </button>

    <!-- Stop Button -->
    <button
      v-if="status === 'running'"
      @click.stop="emit('stop', nodeId, serviceName)"
      :disabled="isActionInProgress"
      :class="`flex ${buttonSize} text-autobot-error hover:bg-autobot-error-bg rounded-sm disabled:opacity-50`"
      :title="$t('orchestration.serviceActionButtons.stopService')"
    >
      <BaseSpinner v-if="isActiveAction('stop')" size="sm" />
      <Icon v-else name="stop-solid" size="sm" filled />
    </button>

    <!-- Restart Button -->
    <button
      @click.stop="emit('restart', nodeId, serviceName)"
      :disabled="isActionInProgress"
      :class="`flex ${buttonSize} text-autobot-text-link hover:bg-autobot-info-bg rounded-sm disabled:opacity-50`"
      :title="$t('orchestration.serviceActionButtons.restartService')"
    >
      <BaseSpinner v-if="isActiveAction('restart')" size="sm" />
      <Icon v-else name="refresh" size="sm" />
    </button>
  </div>
</template>
