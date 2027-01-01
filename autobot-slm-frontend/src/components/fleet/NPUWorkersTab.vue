// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

<script setup lang="ts">
import { BaseAlert } from '@autobot/ui'
/**
 * NPUWorkersTab - NPU Workers management as a Fleet tab
 *
 * Provides NPU worker management with sub-tab navigation:
 * Overview, Monitor, Performance, Load Balancing.
 *
 * Related to Issue #255 (Service Authentication), enhanced in Issue #590.
 */

import { ref, computed, onMounted, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useFleetStore } from '@/stores/fleet'
import { failureText } from '@/stores/fleetContext'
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

const { t } = useI18n()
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
let errorFromLists = false // the banner is about the node lists: a later good read of them clears it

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

  let listsRead = false
  try {
    await fleetStore.fetchNodes()
    await fleetStore.fetchNpuNodes()
    listsRead = true
    await fleetStore.fetchNpuLoadBalancing()
  } catch (e) {
    errorFromLists = !listsRead
    error.value = failureText(e, t('common.errors.unknown'))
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
  fleetStore.fetchNpuNodes().then(() => {
    if (errorFromLists) error.value = null
  }).catch((e) => {
    errorFromLists = true
    error.value = failureText(e, t('common.errors.unknown'))
  })
}, { deep: true })
</script>

<template>
  <div>
    <!-- Summary Stats -->
    <div class="grid grid-cols-1 md:grid-cols-4 gap-4 mb-6">
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-4">
        <div class="flex items-center gap-3">
          <div class="p-2 bg-autobot-pill-info-bg rounded-lg">
            <svg class="w-5 h-5 text-autobot-text-link" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 3v2m6-2v2M9 19v2m6-2v2M5 9H3m2 6H3m18-6h-2m2 6h-2M7 19h10a2 2 0 002-2V7a2 2 0 00-2-2H7a2 2 0 00-2 2v10a2 2 0 002 2zM9 9h6v6H9V9z" />
            </svg>
          </div>
          <div>
            <p class="text-sm text-autobot-text-tertiary">{{ $t('fleet.nPUWorkersTab.nPUNodes') }}</p>
            <p class="text-2xl font-semibold text-autobot-text-primary">{{ npuNodes.length }}</p>
          </div>
        </div>
      </div>

      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-4">
        <div class="flex items-center gap-3">
          <div class="p-2 bg-autobot-pill-ok-bg rounded-lg">
            <svg class="w-5 h-5 text-autobot-success" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
            </svg>
          </div>
          <div>
            <p class="text-sm text-autobot-text-tertiary">{{ $t('fleet.nPUWorkersTab.healthy') }}</p>
            <p class="text-2xl font-semibold text-autobot-text-primary">{{ healthyNpuNodes }}</p>
          </div>
        </div>
      </div>

      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-4">
        <div class="flex items-center gap-3">
          <div class="p-2 bg-autobot-illus-2-tint rounded-lg">
            <svg class="w-5 h-5 text-autobot-text-primary" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19.428 15.428a2 2 0 00-1.022-.547l-2.387-.477a6 6 0 00-3.86.517l-.318.158a6 6 0 01-3.86.517L6.05 15.21a2 2 0 00-1.806.547M8 4h8l-1 1v5.172a2 2 0 00.586 1.414l5 5c1.26 1.26.367 3.414-1.415 3.414H4.828c-1.782 0-2.674-2.154-1.414-3.414l5-5A2 2 0 009 10.172V5L8 4z" />
            </svg>
          </div>
          <div>
            <p class="text-sm text-autobot-text-tertiary">{{ $t('fleet.nPUWorkersTab.totalModels') }}</p>
            <p class="text-2xl font-semibold text-autobot-text-primary">{{ totalModels }}</p>
          </div>
        </div>
      </div>

      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-4">
        <div class="flex items-center gap-3">
          <div class="p-2 bg-autobot-pill-warn-bg rounded-lg">
            <svg class="w-5 h-5 text-autobot-warning" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13 10V3L4 14h7v7l9-11h-7z" />
            </svg>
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
          <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 4v16m8-8H4" />
          </svg>
          {{ $t('fleet.nPUWorkersTab.assignNPURole') }}
        </button>

        <button
          @click="refreshAll"
          :disabled="loading"
          class="px-4 py-2 bg-autobot-bg-secondary border border-autobot-border-strong text-autobot-text-secondary rounded-lg hover:bg-autobot-bg-hover transition-colors flex items-center gap-2 text-sm"
        >
          <svg
            :class="['w-4 h-4', loading ? 'animate-spin' : '']"
            fill="none" stroke="currentColor" viewBox="0 0 24 24"
          >
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
          </svg>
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
      <div v-if="npuNodes.length === 0 && !loading && !error" class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-12 text-center">
        <div class="mx-auto w-16 h-16 bg-autobot-bg-tertiary rounded-full flex items-center justify-center mb-4">
          <svg class="w-8 h-8 text-autobot-text-tertiary" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 3v2m6-2v2M9 19v2m6-2v2M5 9H3m2 6H3m18-6h-2m2 6h-2M7 19h10a2 2 0 002-2V7a2 2 0 00-2-2H7a2 2 0 00-2 2v10a2 2 0 002 2zM9 9h6v6H9V9z" />
          </svg>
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
