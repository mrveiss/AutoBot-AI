<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * RedisServicePanel - Start/Stop/Restart and logs for the Redis service
 *
 * Acts on the node that holds the `redis` role, through that role's systemd
 * unit, with the SLM's own node-service API (#16245): state, PID and memory
 * from GET /nodes/{nodeId}/services, actions from
 * POST /nodes/{nodeId}/services/{service}/{action}, and the journal through
 * ServiceLogsModal. Polls every 10 seconds. A value the SLM does not report
 * shows as unknown.
 *
 * Related to Issue #3381
 */

import { formatFleetTime } from '@/composables/useTimezone'
import { ref, computed, watch } from 'vue'
import i18n from '@/i18n'
import { useSlmApi } from '@/composables/useSlmApi'
import type { NodeService, ServiceActionResponse } from '@/types/slm'
import ServiceLogsModal from '@/components/fleet/ServiceLogsModal.vue'
import { BaseAlert, BaseModal, PollingPausedAlert, formatBytes, createLogger, BaseSpinner, Icon } from '@autobot/ui'
import { useDashboardPoller } from '@/composables/useDashboardPoller'

type RedisServiceAction = 'start' | 'stop' | 'restart'

const props = defineProps<{
  /** Node holding the `redis` role; unset while role owners load, or when no node holds it. */
  nodeId?: string
  /** The `redis` role's systemd unit. */
  serviceName?: string
}>()

const t = i18n.global.t.bind(i18n.global)

const logger = createLogger('RedisServicePanel')
const api = useSlmApi()

const POLL_INTERVAL_MS = 10_000
const SUCCESS_BANNER_MS = 4_000

const ACTIONS: Record<RedisServiceAction, (nodeId: string, serviceName: string) => Promise<ServiceActionResponse>> = {
  start: api.startService,
  stop: api.stopService,
  restart: api.restartService,
}

// -----------------------------------------------------------------------
// State
// -----------------------------------------------------------------------

const service = ref<NodeService | null>(null)
const hasFetched = ref(false)
const isLoading = ref(false)
const isActionInProgress = ref(false)
const currentAction = ref<RedisServiceAction | null>(null)
const errorMessage = ref<string | null>(null)
const successMessage = ref<string | null>(null)
const showStopConfirm = ref(false)
const logsServiceName = ref<string | null>(null)


const hasTarget = computed(() => Boolean(props.nodeId && props.serviceName))
const isRunning = computed(() => service.value?.status === 'running')
const isNotReported = computed(() => hasTarget.value && hasFetched.value && !service.value && !errorMessage.value)

const stateText = computed(() => {
  const unit = service.value
  if (!unit?.active_state) return t('redisServicePanel.unknown')
  return unit.sub_state ? `${unit.active_state} (${unit.sub_state})` : unit.active_state
})

const memoryText = computed(() =>
  formatBytes(service.value?.memory_bytes ?? null, {
    units: ['B', 'KB', 'MB', 'GB'],
    decimals: 1,
    keepTrailingZeros: true,
    integerBase: true,
    nullText: t('redisServicePanel.unknown'),
  }),
)

// -----------------------------------------------------------------------
// Helpers
// -----------------------------------------------------------------------

function statusDotClass(status: string | undefined): string {
  switch (status) {
    case 'running': return 'bg-autobot-dot-ok'
    case 'stopped': return 'bg-autobot-dot-idle'
    case 'failed':
    case 'crash-loop': return 'bg-autobot-dot-bad'
    default: return 'bg-autobot-dot-warn'
  }
}

function statusTextClass(status: string | undefined): string {
  switch (status) {
    case 'running': return 'text-autobot-pill-ok-fg'
    case 'stopped': return 'text-autobot-text-secondary'
    case 'failed':
    case 'crash-loop': return 'text-autobot-error'
    default: return 'text-autobot-pill-warn-fg'
  }
}

// -----------------------------------------------------------------------
// API calls
// -----------------------------------------------------------------------

/** Whether the last status read failed; the poller counts this, not the shared errorMessage. */
const statusFailed = ref(false)

async function fetchStatus(): Promise<void> {
  statusFailed.value = false
  if (!props.nodeId || !props.serviceName) {
    service.value = null
    return
  }
  isLoading.value = true
  try {
    const response = await api.getNodeServices(props.nodeId, { search: props.serviceName })
    // `search` is a substring match, so take the exact unit only
    service.value = response.services.find((unit) => unit.service_name === props.serviceName) ?? null
    errorMessage.value = null
  } catch (err) {
    logger.error('Failed to fetch Redis status:', err)
    // A failed read says nothing about the unit now, so drop the last value
    service.value = null
    statusFailed.value = true
    errorMessage.value = t('redisServicePanel.fetchStatusFailed')
  } finally {
    isLoading.value = false
    hasFetched.value = true
  }
}

// #19482: the shared dashboard policy (stop on unmount and after repeated failures, paused alert)
// errorMessage is shared with performAction, so the tick reads its own statusFailed flag.
const statusPoller = useDashboardPoller(async () => {
  await fetchStatus()
  if (statusFailed.value) throw new Error(errorMessage.value ?? 'status read failed')
}, POLL_INTERVAL_MS)

async function performAction(action: RedisServiceAction): Promise<void> {
  if (isActionInProgress.value || !props.nodeId || !props.serviceName) return
  isActionInProgress.value = true
  currentAction.value = action
  errorMessage.value = null
  successMessage.value = null

  try {
    const result = await ACTIONS[action](props.nodeId, props.serviceName)
    await fetchStatus()
    if (result.success) {
      successMessage.value = t('redisServicePanel.actionSucceeded', { action })
      setTimeout(() => { successMessage.value = null }, SUCCESS_BANNER_MS)
    } else {
      errorMessage.value = result.message || t('redisServicePanel.actionFailed', { action })
    }
  } catch (err) {
    logger.error(`Failed to ${action} Redis service:`, err)
    errorMessage.value = t('redisServicePanel.actionFailed', { action })
  } finally {
    isActionInProgress.value = false
    currentAction.value = null
  }
}

function requestStop(): void {
  showStopConfirm.value = true
}

function confirmStop(): void {
  showStopConfirm.value = false
  performAction('stop')
}

function cancelStop(): void {
  showStopConfirm.value = false
}

function openLogs(): void {
  logsServiceName.value = props.serviceName ?? null
}

// -----------------------------------------------------------------------
// Lifecycle
// -----------------------------------------------------------------------

// Role owners load after mount, so the target can arrive late or change
watch(
  () => [props.nodeId, props.serviceName],
  () => {
    hasFetched.value = false
    statusPoller.start(`${props.nodeId}:${props.serviceName}`)
  },
  { immediate: true },
)
</script>

<template>
  <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border">
    <PollingPausedAlert
      :poller="statusPoller"
      :message="t('common.polling.paused')"
      :retry-label="t('common.polling.retry')"
      @retry="statusPoller.start(`${props.nodeId}:${props.serviceName}`)"
    />
    <!-- Header -->
    <div class="flex items-center justify-between px-4 py-3 border-b border-autobot-border">
      <div class="flex items-center gap-3">
        <!-- Redis icon -->
        <div class="w-8 h-8 rounded-md bg-autobot-pill-bad-bg flex items-center justify-center">
          <Icon name="database" class="text-autobot-pill-bad-fg" />
        </div>
        <div>
          <h3 class="text-base font-semibold text-autobot-text-primary">{{ $t('redisServicePanel.redisService') }}</h3>
          <p class="text-xs text-autobot-text-tertiary">{{ $t('redisServicePanel.inMemoryDataStore') }}</p>
        </div>
        <!-- Status badge -->
        <div v-if="hasTarget && hasFetched && !isLoading" class="flex items-center gap-1.5">
          <span :class="['w-2.5 h-2.5 rounded-full', statusDotClass(service?.status)]"></span>
          <span :class="['text-sm font-medium capitalize', statusTextClass(service?.status)]">
            {{ service ? service.status : $t('redisServicePanel.unknown') }}
          </span>
        </div>
        <div v-else-if="isLoading" class="flex items-center gap-1.5 text-autobot-text-tertiary text-sm">
          <BaseSpinner size="sm" />
          {{ $t('redisServicePanel.checking') }}
        </div>
      </div>

      <!-- Refresh button -->
      <button
        @click="statusPoller.start(`${props.nodeId}:${props.serviceName}`)"
        :disabled="!hasTarget || isLoading || isActionInProgress"
        class="flex p-1.5 text-autobot-text-tertiary hover:text-autobot-text-secondary disabled:opacity-40 transition-colors"
        :title="$t('redisServicePanel.refreshStatus')"
        :aria-label="$t('redisServicePanel.refreshStatus')"
      >
        <Icon name="refresh" size="sm" :spin="isLoading" />
      </button>
    </div>

    <!-- No node holds the redis role -->
    <div v-if="!hasTarget" class="px-4 py-3 border-b border-autobot-border text-sm text-autobot-text-secondary">
      {{ $t('redisServicePanel.noRedisNode') }}
    </div>
    <!-- The node does not report the unit -->
    <div v-else-if="isNotReported" class="px-4 py-3 border-b border-autobot-border text-sm text-autobot-text-secondary">
      {{ $t('redisServicePanel.notReported', { service: serviceName, node: nodeId }) }}
    </div>

    <!-- Success / Error banners -->
    <BaseAlert
      v-if="successMessage"
      variant="success"
      size="compact"
      :message="successMessage"
      dismissible
      :dismiss-label="$t('redisServicePanel.dismiss')"
      @dismiss="successMessage = null"
    />
    <BaseAlert
      v-if="errorMessage"
      variant="error"
      size="compact"
      :message="errorMessage"
      dismissible
      :dismiss-label="$t('redisServicePanel.dismiss')"
      @dismiss="errorMessage = null"
    />

    <!-- Metrics grid -->
    <div class="grid grid-cols-1 sm:grid-cols-3 gap-px bg-autobot-bg-tertiary border-b border-autobot-border">
      <div class="bg-autobot-bg-secondary px-4 py-3">
        <div class="text-xs text-autobot-text-tertiary mb-0.5">{{ $t('redisServicePanel.state') }}</div>
        <div class="text-sm font-semibold text-autobot-text-primary">{{ stateText }}</div>
      </div>
      <div class="bg-autobot-bg-secondary px-4 py-3">
        <div class="text-xs text-autobot-text-tertiary mb-0.5">{{ $t('redisServicePanel.mainPid') }}</div>
        <div class="text-sm font-semibold text-autobot-text-primary">
          {{ service?.main_pid ?? $t('redisServicePanel.unknown') }}
        </div>
      </div>
      <div class="bg-autobot-bg-secondary px-4 py-3">
        <div class="text-xs text-autobot-text-tertiary mb-0.5">{{ $t('redisServicePanel.memoryUsed') }}</div>
        <div class="text-sm font-semibold text-autobot-text-primary">{{ memoryText }}</div>
      </div>
    </div>

    <!-- Action buttons -->
    <div class="flex items-center gap-2 px-4 py-3">
      <!-- Start -->
      <button
        @click="performAction('start')"
        :disabled="!hasTarget || isActionInProgress || isRunning"
        class="inline-flex items-center gap-1.5 px-3 py-1.5 text-sm font-medium rounded-md border transition-colors
               text-autobot-pill-ok-fg border-autobot-success-light bg-autobot-success-bg hover:bg-autobot-pill-ok-bg
               disabled:opacity-40 disabled:cursor-not-allowed"
      >
        <BaseSpinner v-if="currentAction === 'start'" size="sm" />
        <Icon v-else name="play-solid" size="sm" filled />
        {{ $t('redisServicePanel.start') }}
      </button>

      <!-- Stop -->
      <button
        @click="requestStop"
        :disabled="!hasTarget || isActionInProgress || !isRunning"
        class="inline-flex items-center gap-1.5 px-3 py-1.5 text-sm font-medium rounded-md border transition-colors
               text-autobot-pill-bad-fg border-autobot-error-light bg-autobot-pill-bad-bg hover:bg-(--bad-bg-hover)
               disabled:opacity-40 disabled:cursor-not-allowed"
      >
        <BaseSpinner v-if="currentAction === 'stop'" size="sm" />
        <Icon v-else name="stop-solid" size="sm" filled />
        {{ $t('redisServicePanel.stop') }}
      </button>

      <!-- Restart -->
      <button
        @click="performAction('restart')"
        :disabled="!hasTarget || isActionInProgress"
        class="inline-flex items-center gap-1.5 px-3 py-1.5 text-sm font-medium rounded-md border transition-colors
               text-autobot-text-primary border-autobot-primary-light bg-autobot-info-bg hover:bg-autobot-pill-info-bg
               disabled:opacity-40 disabled:cursor-not-allowed"
      >
        <BaseSpinner v-if="currentAction === 'restart'" size="sm" />
        <Icon v-else name="refresh" size="sm" />
        {{ $t('redisServicePanel.restart') }}
      </button>

      <!-- Logs -->
      <button
        @click="openLogs"
        :disabled="!hasTarget"
        class="inline-flex items-center gap-1.5 px-3 py-1.5 text-sm font-medium rounded-md border transition-colors
               text-autobot-text-secondary border-autobot-border-strong bg-autobot-bg-secondary hover:bg-autobot-bg-hover
               disabled:opacity-40 disabled:cursor-not-allowed"
      >
        <Icon name="file-alt" size="sm" />
        {{ $t('redisServicePanel.viewLogs') }}
      </button>

      <!-- Last checked -->
      <span v-if="service?.last_checked" class="ml-auto text-xs text-autobot-text-tertiary">{{ $t('redisServicePanel.checkedValue0', { value0: formatFleetTime(service.last_checked) }) }}</span>
    </div>

    <!-- Journal for the unit on its node -->
    <ServiceLogsModal
      v-if="nodeId"
      :node-id="nodeId"
      :service-name="logsServiceName"
      @close="logsServiceName = null"
    />

    <!-- Stop confirmation dialog -->
    <BaseModal
      v-model="showStopConfirm"
      :title="$t('redisServicePanel.stopRedisService')"
      size="sm"
      :close-label="$t('ui.modal.closeDialog')"
    >
      <p class="text-sm text-autobot-text-secondary">
        {{ $t('redisServicePanel.stoppingRedisWillInterrupt') }}
      </p>
      <template #actions>
        <button
          @click="cancelStop"
          class="px-4 py-2 text-sm font-medium text-autobot-text-secondary bg-autobot-bg-secondary border border-autobot-border-strong rounded-md hover:bg-autobot-bg-hover"
        >
          {{ $t('redisServicePanel.cancel') }}
        </button>
        <button
          @click="confirmStop"
          class="px-4 py-2 text-sm font-medium text-(--text-on-error) bg-autobot-error-solid border border-transparent rounded-md hover:bg-(--color-error-solid-hover)"
        >
          {{ $t('redisServicePanel.stopRedis') }}
        </button>
      </template>
    </BaseModal>
  </div>
</template>
