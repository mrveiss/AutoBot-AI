// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

<script setup lang="ts">
import { BaseAlert, BaseSwitch, PollingPausedAlert, useToast, createLogger } from '@autobot/ui'
/**
 * LoadBalancingView - NPU Worker Load Balancing Visualization
 *
 * Displays load balancing strategy configuration, task distribution
 * across NPU workers as horizontal bar charts, per-worker load
 * overview cards, and rebalancing controls.
 *
 * Auto-refreshes every 10 seconds.
 *
 * Related to Issue #590 (NPU Dashboard Improvements).
 */

import { ref, computed, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { useFleetStore } from '@/stores/fleet'
import { useFigureText } from '@/composables/useFigureText'
import NPUUsageBar from './NPUUsageBar.vue'
import { throwIfFailed, useDashboardPoller } from '@/composables/useDashboardPoller'
import type {
  NPULoadBalancingConfig,
  NPUFleetMetrics,
  NPUWorkerMetrics,
} from '@/types/slm'
import { LOAD_BALANCING_POLL_INTERVAL_MS, NPU_SPREAD_HIGH_PERCENT, NPU_SPREAD_MODERATE_PERCENT, QUEUE_SHARE_CRITICAL_PERCENT, QUEUE_SHARE_WARN_PERCENT } from '@/constants/monitoring'

const logger = createLogger('LoadBalancingView')

const fleetStore = useFleetStore()
const { t } = useI18n()
const { showToast } = useToast()

// ============================================================
// State
// ============================================================

const loading = ref(false)
const saving = ref(false)
const error = ref<string | null>(null)
const autoRebalance = ref(false)

const selectedStrategy = ref<NPULoadBalancingConfig['strategy']>('round-robin')

// ============================================================
// Computed
// ============================================================

const fleetMetrics = computed<NPUFleetMetrics | null>(
  () => fleetStore.npuFleetMetrics
)

const workerMetrics = computed<NPUWorkerMetrics[]>(
  () => fleetMetrics.value?.node_metrics ?? []
)

const currentConfig = computed<NPULoadBalancingConfig | null>(
  () => fleetStore.npuLoadBalancingConfig
)

const maxQueueDepth = computed(() => {
  if (workerMetrics.value.length === 0) return 1
  return Math.max(...workerMetrics.value.map(w => w.queue_depth ?? 0), 1)
})

/** The sum over the workers that report it; null when none does. */
const totalQueueDepth = computed(() => fleetMetrics.value?.total_queue_depth ?? null)

const shown = useFigureText()

/**
 * Workers sorted by utilization, highest first; those that do not report it last.
 */
const sortedWorkers = computed(() => {
  return [...workerMetrics.value].sort(
    (a, b) => (b.utilization ?? -1) - (a.utilization ?? -1)
  )
})

const strategyDescriptions: Record<NPULoadBalancingConfig['strategy'], string> = {
  'round-robin': 'Distributes requests evenly across all NPU workers in sequence.',
  'least-loaded': 'Routes each request to the worker with the lowest current utilization.',
  'model-affinity': 'Routes requests to workers that already have the required model loaded.',
}

// ============================================================
// Helpers
// ============================================================

/**
 * Resolve the hostname for a worker from the fleet store nodes.
 */
function getWorkerHostname(nodeId: string): string {
  const node = fleetStore.getNode(nodeId)
  return node?.hostname ?? nodeId
}

/**
 * Resolve the IP address for a worker from the fleet store nodes.
 */
function getWorkerIp(nodeId: string): string {
  const node = fleetStore.getNode(nodeId)
  return node?.ip_address ?? 'N/A'
}

/**
 * Get the worker config (priority, weight, assigned models) from the store cache.
 */
function getWorkerConfig(nodeId: string) {
  return fleetStore.npuWorkerConfigs.get(nodeId)
}

/**
 * Return the bar color class based on queue depth relative to max.
 */
function queueBarColor(queueDepth: number): string {
  if (maxQueueDepth.value === 0) return 'bg-autobot-dot-ok'
  const ratio = queueDepth / maxQueueDepth.value
  if (ratio > QUEUE_SHARE_CRITICAL_PERCENT / 100) return 'bg-autobot-dot-bad'
  if (ratio >= QUEUE_SHARE_WARN_PERCENT / 100) return 'bg-autobot-dot-warn'
  return 'bg-autobot-dot-ok'
}

/**
 * The worker's share of all queued tasks in percent, or null when it did not report its queue.
 */
function queueShare(queueDepth: number | null | undefined): number | null {
  if (queueDepth === null || queueDepth === undefined) return null
  if (!totalQueueDepth.value) return 0
  return Math.round((queueDepth / totalQueueDepth.value) * 100)
}

// ============================================================
// Actions
// ============================================================

/**
 * Load all data: fleet metrics, load balancing config, worker configs.
 * The poller's tick follows the dashboard (nodes) read: only fetchNodes throws, the store's
 * NPU fetches swallow their errors, so an NPU-only outage does not pause the poller.
 */
async function refreshData(): Promise<void> {
  loading.value = true
  error.value = null

  try {
    await Promise.all([
      fleetStore.fetchNodes(),
      fleetStore.fetchNpuFleetMetrics(),
      fleetStore.fetchNpuLoadBalancing(),
    ])

    // Sync selected strategy with fetched config
    if (currentConfig.value) {
      selectedStrategy.value = currentConfig.value.strategy
    }

    // Fetch per-worker configs for priority/weight display
    const nodeMetrics = fleetMetrics.value?.node_metrics ?? []
    // One node's failed config read is logged and does not hide the others' (the store rethrows it).
    const results = await Promise.allSettled(
      nodeMetrics.map(m => fleetStore.fetchNpuWorkerConfig(m.node_id))
    )
    results.forEach((r, i) => {
      if (r.status === 'rejected') logger.warn(`Worker config load failed for ${nodeMetrics[i].node_id}`, r.reason)
    })
  } catch (e) {
    const msg = e instanceof Error ? e.message : t('fleet.loadBalancingView.failedToLoadData')
    error.value = msg
    logger.error('refreshData failed:', msg)
  } finally {
    loading.value = false
  }
}

/**
 * Save the selected load balancing strategy.
 */
async function saveStrategy(): Promise<void> {
  saving.value = true
  error.value = null

  try {
    const config: NPULoadBalancingConfig = {
      strategy: selectedStrategy.value,
      modelAffinity: currentConfig.value?.modelAffinity ?? {},
    }
    await fleetStore.updateNpuLoadBalancing(config)
    showToast(t('fleet.loadBalancingView.strategyUpdated'), 'success')
    logger.info('Strategy updated to', selectedStrategy.value)
  } catch (e) {
    const msg = e instanceof Error ? e.message : t('fleet.loadBalancingView.failedToSaveStrategy')
    error.value = msg
    logger.error('saveStrategy failed:', msg)
  } finally {
    saving.value = false
  }
}

/**
 * Trigger a manual rebalance by refreshing fleet metrics.
 */
async function rebalanceNow(): Promise<void> {
  loading.value = true
  error.value = null

  try {
    await fleetStore.fetchNpuFleetMetrics()
    showToast(t('fleet.loadBalancingView.metricsRefreshed'), 'success')
    logger.info('Manual rebalance triggered')
  } catch (e) {
    const msg = e instanceof Error ? e.message : t('fleet.loadBalancingView.rebalanceFailed')
    error.value = msg
    logger.error('rebalanceNow failed:', msg)
  } finally {
    loading.value = false
  }
}

/**
 * Compute the recommended action when auto-rebalance is toggled on.
 */
const autoRebalanceRecommendation = computed(() => {
  if (!autoRebalance.value) return null
  if (workerMetrics.value.length < 2) return t('fleet.loadBalancingView.needTwoWorkers')

  const utils = workerMetrics.value.map(w => w.utilization).filter((u): u is number => typeof u === 'number')
  if (utils.length < 2) return t('fleet.loadBalancingView.utilizationNotReported')

  const maxUtil = Math.max(...utils)
  const minUtil = Math.min(...utils)
  const spread = maxUtil - minUtil

  if (spread > NPU_SPREAD_HIGH_PERCENT) {
    return t('fleet.loadBalancingView.highUtilizationSpread', { spread: spread.toFixed(0) })
  }
  if (spread > NPU_SPREAD_MODERATE_PERCENT) {
    return t('fleet.loadBalancingView.moderateUtilizationSpread', { spread: spread.toFixed(0) })
  }
  return t('fleet.loadBalancingView.loadWellDistributed')
})

// ============================================================
// Lifecycle
// ============================================================

// #19482: the shared dashboard policy (stop on unmount and after repeated failures, paused alert)
const refreshPoller = useDashboardPoller(throwIfFailed(refreshData, error), LOAD_BALANCING_POLL_INTERVAL_MS)

onMounted(() => refreshPoller.start(''))
</script>

<template>
  <div class="space-y-6">
    <PollingPausedAlert :poller="refreshPoller" :message="t('common.polling.paused')" :retry-label="t('common.polling.retry')" @retry="refreshPoller.start('')" />

    <!-- Error Banner -->
    <BaseAlert v-if="error" variant="error" :message="error" />

    <!-- ============================================================ -->
    <!-- Strategy Configuration                                        -->
    <!-- ============================================================ -->
    <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
      <h2 class="text-lg font-semibold text-autobot-text-primary mb-4">{{ $t('fleet.loadBalancingView.strategyConfiguration') }}</h2>

      <div class="flex flex-col sm:flex-row sm:items-end gap-4">
        <div class="flex-1">
          <label
            for="lb-strategy"
            class="block text-sm font-medium text-autobot-text-secondary mb-1"
          >
            {{ $t('fleet.loadBalancingView.currentStrategy') }}
          </label>
          <select
            id="lb-strategy"
            v-model="selectedStrategy"
            class="w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary bg-autobot-bg-input text-sm"
          >
            <option value="round-robin">{{ $t('fleet.loadBalancingView.roundRobin') }}</option>
            <option value="least-loaded">{{ $t('fleet.loadBalancingView.leastLoaded') }}</option>
            <option value="model-affinity">{{ $t('fleet.loadBalancingView.modelAffinity') }}</option>
          </select>
          <p class="text-xs text-autobot-text-tertiary mt-1">
            {{ strategyDescriptions[selectedStrategy] }}
          </p>
        </div>

        <button
          @click="saveStrategy"
          :disabled="saving || selectedStrategy === currentConfig?.strategy"
          class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed text-sm font-medium whitespace-nowrap"
        >
          {{ saving ? $t('fleet.loadBalancingView.saving') : $t('fleet.loadBalancingView.saveStrategy') }}
        </button>
      </div>
    </div>

    <!-- ============================================================ -->
    <!-- Task Distribution Bar Chart                                   -->
    <!-- ============================================================ -->
    <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
      <h2 class="text-lg font-semibold text-autobot-text-primary mb-4">{{ $t('fleet.loadBalancingView.taskDistribution') }}</h2>

      <div v-if="workerMetrics.length === 0 && !loading" class="text-sm text-autobot-text-tertiary text-center py-8">
        {{ $t('fleet.loadBalancingView.noNPUWorkerMetrics') }}
      </div>

      <div v-else class="space-y-3">
        <div
          v-for="worker in workerMetrics"
          :key="worker.node_id"
          class="flex items-center gap-4"
        >
          <!-- Worker label -->
          <div class="w-36 shrink-0 text-sm">
            <span class="font-medium text-autobot-text-primary truncate block">
              {{ getWorkerHostname(worker.node_id) }}
            </span>
          </div>

          <!-- Bar -->
          <div class="flex-1 h-6 bg-autobot-bg-tertiary rounded-full overflow-hidden relative">
            <div
              v-if="worker.queue_depth !== null && worker.queue_depth !== undefined"
              :class="['h-full rounded-full transition-all duration-500', queueBarColor(worker.queue_depth)]"
              :style="{ width: `${Math.max(queueShare(worker.queue_depth) ?? 0, 2)}%` }"
            />
            <span
              v-if="worker.queue_depth"
              class="absolute inset-0 flex items-center justify-center text-xs font-medium"
              :class="(queueShare(worker.queue_depth) ?? 0) > 40 ? 'text-white' : 'text-autobot-text-secondary'"
            >{{ $t('fleet.loadBalancingView.value0Tasks', { value0: worker.queue_depth }) }}</span>
          </div>

          <!-- Percentage -->
          <div class="shrink-0 text-right text-sm font-medium text-autobot-text-secondary">
            {{ shown(queueShare(worker.queue_depth), 0, '%') }}
          </div>
        </div>
      </div>

      <!-- Total summary -->
      <div
        v-if="workerMetrics.length > 0"
        class="mt-4 pt-3 border-t border-autobot-border-subtle flex items-center justify-between text-sm text-autobot-text-tertiary"
      >
        <span>{{ $t('fleet.loadBalancingView.totalQueueDepthAcross') }}</span>
        <span class="font-medium text-autobot-text-primary">{{ shown(totalQueueDepth) }}</span>
      </div>
    </div>

    <!-- ============================================================ -->
    <!-- Worker Load Overview                                          -->
    <!-- ============================================================ -->
    <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
      <h2 class="text-lg font-semibold text-autobot-text-primary mb-4">{{ $t('fleet.loadBalancingView.workerLoadOverview') }}</h2>

      <div v-if="sortedWorkers.length === 0 && !loading" class="text-sm text-autobot-text-tertiary text-center py-8">
        {{ $t('fleet.loadBalancingView.noNPUWorkersFound') }}
      </div>

      <div v-else class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
        <div
          v-for="worker in sortedWorkers"
          :key="worker.node_id"
          class="border border-autobot-border rounded-lg p-4 hover:border-autobot-primary-light transition-colors"
        >
          <!-- Header: hostname + IP -->
          <div class="mb-3">
            <h3 class="font-medium text-autobot-text-primary text-sm">
              {{ getWorkerHostname(worker.node_id) }}
            </h3>
            <p class="text-xs text-autobot-text-tertiary">{{ getWorkerIp(worker.node_id) }}</p>
          </div>

          <!-- Utilization bar -->
          <NPUUsageBar
            class="mb-3"
            :label="$t('fleet.loadBalancingView.utilization')"
            :text="shown(worker.utilization, 1, '%')"
            :percent="worker.utilization"
          />

          <!-- Stats grid -->
          <div class="grid grid-cols-2 gap-2 text-center">
            <div class="p-2 bg-autobot-bg-secondary rounded-sm">
              <p class="text-sm font-semibold text-autobot-text-primary">{{ shown(worker.queue_depth) }}</p>
              <p class="text-xs text-autobot-text-tertiary">{{ $t('fleet.loadBalancingView.queueDepth') }}</p>
            </div>
            <div class="p-2 bg-autobot-bg-secondary rounded-sm">
              <p class="text-sm font-semibold text-autobot-text-primary">
                {{ getWorkerConfig(worker.node_id)?.assigned_models?.length ?? 0 }}
              </p>
              <p class="text-xs text-autobot-text-tertiary">{{ $t('fleet.loadBalancingView.models') }}</p>
            </div>
          </div>

          <!-- Priority & Weight (from worker config) -->
          <div
            v-if="getWorkerConfig(worker.node_id)"
            class="mt-3 flex items-center gap-3 text-xs text-autobot-text-tertiary"
          >
            <span>
              {{ $t('fleet.loadBalancingView.priority') }}
              <span class="font-medium text-autobot-text-secondary">
                {{ getWorkerConfig(worker.node_id)?.priority ?? '-' }}
              </span>
            </span>
            <span>
              {{ $t('fleet.loadBalancingView.weight') }}
              <span class="font-medium text-autobot-text-secondary">
                {{ getWorkerConfig(worker.node_id)?.weight ?? '-' }}
              </span>
            </span>
          </div>
        </div>
      </div>
    </div>

    <!-- ============================================================ -->
    <!-- Rebalancing Controls                                          -->
    <!-- ============================================================ -->
    <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
      <h2 class="text-lg font-semibold text-autobot-text-primary mb-4">{{ $t('fleet.loadBalancingView.rebalancingControls') }}</h2>

      <div class="flex flex-col sm:flex-row sm:items-center gap-4">
        <!-- Rebalance Now button -->
        <button
          @click="rebalanceNow"
          :disabled="loading || workerMetrics.length === 0"
          class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed text-sm font-medium flex items-center gap-2"
        >
          <svg
            :class="['w-4 h-4', loading ? 'animate-spin' : '']"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
          </svg>
          {{ loading ? $t('fleet.loadBalancingView.refreshing') : $t('fleet.loadBalancingView.rebalanceNow') }}
        </button>

        <!-- Auto-rebalance toggle -->
        <label class="flex items-center gap-2 cursor-pointer select-none">
          <BaseSwitch v-model="autoRebalance" size="sm" :label="$t('fleet.loadBalancingView.autoRebalance')" />
          <span class="text-sm text-autobot-text-secondary">{{ $t('fleet.loadBalancingView.autoRebalance') }}</span>
        </label>
      </div>

      <!-- Auto-rebalance recommendation -->
      <Transition
        enter-active-class="transition-all duration-300 ease-out"
        enter-from-class="opacity-0 max-h-0"
        enter-to-class="opacity-100 max-h-20"
        leave-active-class="transition-all duration-200 ease-in"
        leave-from-class="opacity-100 max-h-20"
        leave-to-class="opacity-0 max-h-0"
      >
        <BaseAlert
          v-if="autoRebalanceRecommendation"
          variant="info"
          size="compact"
          class="mt-4"
          :message="autoRebalanceRecommendation"
        />
      </Transition>
    </div>

    <!-- Loading overlay for initial load -->
    <div
      v-if="loading && workerMetrics.length === 0"
      class="flex items-center justify-center py-12 text-autobot-text-tertiary text-sm"
    >
      <svg class="w-5 h-5 animate-spin mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
      </svg>
      {{ $t('fleet.loadBalancingView.loadingNPUFleetData') }}
    </div>
  </div>
</template>
