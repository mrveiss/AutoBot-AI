// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

<script setup lang="ts">
import { BaseAlert, Icon } from '@autobot/ui'
/**
 * NPUWorkersTab - NPU Workers management as a Fleet tab
 *
 * Provides NPU worker management with sub-tab navigation:
 * Overview, Monitor, Performance, Load Balancing.
 *
 * Related to Issue #255 (Service Authentication), enhanced in Issue #590.
 */

import { ref, computed, onMounted, watch } from 'vue'
import { useFleetStore } from '@/stores/fleet'
import { meanOfReported } from '@/composables/fleetMetricsModel'
import { useFigureText } from '@/composables/useFigureText'
import NPUNodeCard from './NPUNodeCard.vue'
import NPUDetailsPanel from './NPUDetailsPanel.vue'
import AssignNPURoleModal from './AssignNPURoleModal.vue'
import NPUWorkerMonitor from './NPUWorkerMonitor.vue'
import NPUPerformanceMetrics from './NPUPerformanceMetrics.vue'
import LoadBalancingView from './LoadBalancingView.vue'
import NPUWorkersSettings from '@/views/settings/admin/NPUWorkersSettings.vue'
import type { SLMNode } from '@/types/slm'

const fleetStore = useFleetStore()

// Sub-tab navigation (Issue #590)
type SubTab = 'overview' | 'monitor' | 'performance' | 'load-balancing' | 'worker-registry'
const activeTab = ref<SubTab>('overview')

const tabs: { key: SubTab; label: string }[] = [
  { key: 'overview', label: 'Overview' },
  { key: 'monitor', label: 'Monitor' },
  { key: 'performance', label: 'Performance' },
  { key: 'load-balancing', label: 'Load Balancing' },
  { key: 'worker-registry', label: 'Worker Registry' },
]

// State
const loading = ref(false)
const error = ref<string | null>(null)
const selectedNpuNode = ref<SLMNode | null>(null)
// The panel stays mounted once shown, so closing animates it out and returns focus (#14780).
const detailsOpen = ref(false)
const showAssignModal = ref(false)

// Computed
const npuNodes = computed(() => fleetStore.npuNodes)
const nonNpuNodes = computed(() => fleetStore.nonNpuNodes)

const totalModels = computed(() => {
  let count = 0
  for (const node of npuNodes.value) {
    const status = fleetStore.getNpuStatus(node.node_id)
    if (status?.capabilities?.models) {
      count += status.capabilities.models.length
    }
  }
  return count
})

const avgUtilization = computed(() =>
  meanOfReported(npuNodes.value.map((node) => fleetStore.getNpuStatus(node.node_id)?.capabilities?.utilization))
)

const shown = useFigureText()

const healthyNpuNodes = computed(() => {
  return npuNodes.value.filter(n => n.status === 'online').length
})

// Methods
async function refreshAll(): Promise<void> {
  loading.value = true
  error.value = null

  try {
    await fleetStore.fetchNodes()
    await fleetStore.fetchNpuNodes()
    await fleetStore.fetchNpuLoadBalancing()
  } catch (e) {
    error.value = e instanceof Error ? e.message : 'Failed to refresh NPU status'
  } finally {
    loading.value = false
  }
}

function selectNode(node: SLMNode): void {
  selectedNpuNode.value = node
  detailsOpen.value = true
}

function closeDetailsPanel(): void {
  detailsOpen.value = false
}

async function handleRoleAssigned(): Promise<void> {
  showAssignModal.value = false
  await refreshAll()
}

// Load data on mount
onMounted(() => {
  refreshAll()
})

// Watch for node list changes
watch(() => fleetStore.nodeList, () => {
  fleetStore.fetchNpuNodes()
}, { deep: true })
</script>

<template>
  <div>
    <!-- Summary Stats -->
    <div class="grid grid-cols-1 md:grid-cols-4 gap-4 mb-6">
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-4">
        <div class="flex items-center gap-3">
          <div class="flex p-2 bg-autobot-pill-info-bg rounded-lg">
            <Icon name="microchip" class="text-autobot-text-link" />
          </div>
          <div>
            <p class="text-sm text-autobot-text-tertiary">{{ $t('fleet.nPUWorkersTab.nPUNodes') }}</p>
            <p class="text-2xl font-semibold text-autobot-text-primary">{{ npuNodes.length }}</p>
          </div>
        </div>
      </div>

      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-4">
        <div class="flex items-center gap-3">
          <div class="flex p-2 bg-autobot-pill-ok-bg rounded-lg">
            <Icon name="check-circle" class="text-autobot-success" />
          </div>
          <div>
            <p class="text-sm text-autobot-text-tertiary">{{ $t('fleet.nPUWorkersTab.healthy') }}</p>
            <p class="text-2xl font-semibold text-autobot-text-primary">{{ healthyNpuNodes }}</p>
          </div>
        </div>
      </div>

      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-4">
        <div class="flex items-center gap-3">
          <div class="flex p-2 bg-autobot-illus-2-tint rounded-lg">
            <Icon name="vial" class="text-autobot-text-primary" />
          </div>
          <div>
            <p class="text-sm text-autobot-text-tertiary">{{ $t('fleet.nPUWorkersTab.totalModels') }}</p>
            <p class="text-2xl font-semibold text-autobot-text-primary">{{ totalModels }}</p>
          </div>
        </div>
      </div>

      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-4">
        <div class="flex items-center gap-3">
          <div class="flex p-2 bg-autobot-pill-warn-bg rounded-lg">
            <Icon name="bolt" class="text-autobot-warning" />
          </div>
          <div>
            <p class="text-sm text-autobot-text-tertiary">{{ $t('fleet.nPUWorkersTab.avgUtilization') }}</p>
            <p class="text-2xl font-semibold text-autobot-text-primary">{{ shown(avgUtilization, 1, '%') }}</p>
          </div>
        </div>
      </div>
    </div>

    <!-- Sub-Tab Navigation (Issue #590) -->
    <div class="flex items-center justify-between mb-6">
      <div class="flex border-b border-autobot-border">
        <button
          v-for="tab in tabs"
          :key="tab.key"
          @click="activeTab = tab.key"
          :class="[
            'px-4 py-2 text-sm font-medium border-b-2 transition-colors -mb-px',
            activeTab === tab.key
              ? 'border-autobot-primary text-autobot-primary'
              : 'border-transparent text-autobot-text-tertiary hover:text-autobot-text-secondary hover:border-autobot-border-strong',
          ]"
        >
          {{ tab.label }}
        </button>
      </div>

      <div class="flex items-center gap-3">
        <button
          v-if="activeTab === 'overview'"
          @click="showAssignModal = true"
          :disabled="nonNpuNodes.length === 0"
          class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2 text-sm"
        >
          <Icon name="plus" size="sm" />
          {{ $t('fleet.nPUWorkersTab.assignNPURole') }}
        </button>

        <button
          @click="refreshAll"
          :disabled="loading"
          class="px-4 py-2 bg-autobot-bg-secondary border border-autobot-border-strong text-autobot-text-secondary rounded-lg hover:bg-autobot-bg-hover transition-colors flex items-center gap-2 text-sm"
        >
          <Icon name="refresh" size="sm" :spin="loading" />
          {{ loading ? $t('fleet.nPUWorkersTab.refreshing') : $t('fleet.nPUWorkersTab.refresh') }}
        </button>
      </div>
    </div>

    <!-- Error Message -->
    <BaseAlert v-if="error" variant="error" class="mb-6" :message="error" />

    <!-- Tab Content -->

    <!-- Overview Tab (original content) -->
    <template v-if="activeTab === 'overview'">
      <!-- Empty State -->
      <div v-if="npuNodes.length === 0 && !loading" class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-12 text-center">
        <div class="mx-auto w-16 h-16 bg-autobot-bg-tertiary rounded-full flex items-center justify-center mb-4">
          <Icon name="microchip" size="xl" class="text-autobot-text-tertiary" />
        </div>
        <h3 class="text-lg font-medium text-autobot-text-primary mb-2">{{ $t('fleet.nPUWorkersTab.noNPUWorkers') }}</h3>
        <p class="text-autobot-text-tertiary mb-4">
          {{ $t('fleet.nPUWorkersTab.assignTheNPUWorker') }}
        </p>
        <button
          @click="showAssignModal = true"
          :disabled="nonNpuNodes.length === 0"
          class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors disabled:opacity-50"
        >
          {{ $t('fleet.nPUWorkersTab.assignNPURole') }}
        </button>
      </div>

      <!-- NPU Nodes Grid -->
      <div v-else class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
        <NPUNodeCard
          v-for="node in npuNodes"
          :key="node.node_id"
          :node="node"
          :npu-status="fleetStore.getNpuStatus(node.node_id)"
          @select="selectNode(node)"
        />
      </div>
    </template>

    <!-- Monitor Tab (Issue #590) -->
    <NPUWorkerMonitor
      v-if="activeTab === 'monitor'"
      @select-node="selectNode"
    />

    <!-- Performance Tab (Issue #590) -->
    <NPUPerformanceMetrics v-if="activeTab === 'performance'" />

    <!-- Load Balancing Tab (Issue #590) -->
    <LoadBalancingView v-if="activeTab === 'load-balancing'" />

    <!-- Worker Registry Tab — CRUD + Windows pairing (consolidated from Settings) -->
    <NPUWorkersSettings v-if="activeTab === 'worker-registry'" />

    <!-- Details Panel (shared across tabs) -->
    <NPUDetailsPanel
      v-if="selectedNpuNode"
      :open="detailsOpen"
      :node="selectedNpuNode"
      :npu-status="fleetStore.getNpuStatus(selectedNpuNode.node_id)"
      @close="closeDetailsPanel"
      @refresh="refreshAll"
    />

    <!-- Assign Role Modal -->
    <AssignNPURoleModal
      v-model:visible="showAssignModal"
      :available-nodes="nonNpuNodes"
      @assigned="handleRoleAssigned"
    />
  </div>
</template>
