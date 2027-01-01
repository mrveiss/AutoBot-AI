<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * FleetOverview - Main fleet management page.
 *
 * Issue #754: Added ARIA roles for tabs, dialogs, status indicators,
 * aria-labels for icon-only buttons, and role="dialog" for modals.
 */

import { ref, computed, onMounted, onUnmounted, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { useFleetStore } from '@/stores/fleet'
import { useSlmApi } from '@/composables/useSlmApi'
import { useSlmWebSocket } from '@/composables/useSlmWebSocket'
import { useNodeConnectionTest } from '@/composables/useNodeConnectionTest'
import { useRoles } from '@/composables/useRoles'
import type { SLMNode, NodeHealth } from '@/types/slm'
import { formatCompactRelativeTime } from '@/utils/dateUtils'
import NodeCard from '@/components/fleet/NodeCard.vue'
import FleetSummary from '@/components/fleet/FleetSummary.vue'
import FleetEmptyState from '@/components/fleet/FleetEmptyState.vue'
import FleetIncompleteBanner from '@/components/fleet/FleetIncompleteBanner.vue'
import AddNodeModal from '@/components/AddNodeModal.vue'
import NodeLifecyclePanel from '@/components/fleet/NodeLifecyclePanel.vue'
import NodeServicesPanel from '@/components/fleet/NodeServicesPanel.vue'
import NPUWorkersTab from '@/components/fleet/NPUWorkersTab.vue'
import RoleManagementModal from '@/components/RoleManagementModal.vue'
import DecommissionModal from '@/components/fleet/DecommissionModal.vue'
import EnrollNodeDialog from '@/components/fleet/EnrollNodeDialog.vue'
import InfrastructureView from '@/views/InfrastructureView.vue'
import { BaseModal, BaseDrawer, useToast, createLogger } from '@autobot/ui'

const logger = createLogger('FleetOverview')
const { t } = useI18n()
const { showToast } = useToast()
const fleetStore = useFleetStore()
const slmApi = useSlmApi()
const route = useRoute()
const router = useRouter()

// Connection test composable (Issue #737)
const connectionTest = useNodeConnectionTest()

// Roles composable for re-enrollment (#2681)
const rolesComposable = useRoles()

// WebSocket for real-time updates
const ws = useSlmWebSocket()

// Tab management — route-based
type FleetTab = 'nodes' | 'npu' | 'infrastructure'

function resolveTab(param: unknown): FleetTab {
  const valid: FleetTab[] = ['nodes', 'npu', 'infrastructure']
  return valid.includes(param as FleetTab) ? (param as FleetTab) : 'nodes'
}

const activeTab = computed(() => resolveTab(route.params.tab))

function navigateToTab(tab: FleetTab): void {
  router.push({ name: 'fleet', params: { tab } })
}

watch(() => route.params.tab, (tab) => {
  if (!tab) router.replace({ name: 'fleet', params: { tab: 'nodes' } })
})

// Computed
const nodes = computed(() => fleetStore.nodeList)
const isLoading = computed(() => fleetStore.isLoading)

// Modal states
const showAddNodeModal = ref(false)
const showDeleteConfirm = ref(false)
const showRoleModal = ref(false)
const showLifecyclePanel = ref(false)
const showServicesPanel = ref(false)
const showConnectionTestResult = ref(false)
const showDecommissionModal = ref(false)
const showEnrollDialog = ref(false)

// Selected node for actions
const selectedNode = ref<SLMNode | null>(null)
const editingNode = ref<SLMNode | null>(null)

// Selected node for role management modal (Issue #779)
const selectedNodeForRoles = ref<{ id: string; hostname: string } | null>(null)

// Action states
const isDeleting = ref(false)

// Connection test state from composable (Issue #737)
const connectionTestResult = computed(() => connectionTest.result.value)

// Lifecycle
onMounted(async () => {
  await refreshFleet()
  fleetStore.fetchFleetUpdateSummary().catch(() => showToast(fleetStore.error ?? t('fleet.errors.updateSummary'), 'error'))
  ws.connect()

  watch(() => ws.connected.value, (connected) => {
    if (connected) {
      ws.subscribeAll()
      logger.info('WebSocket connected, subscribed to all nodes')
    }
  }, { immediate: true })

  registerWsHandlers()
})

/**
 * Register all WebSocket event handlers.
 *
 * Helper for FleetOverview onMounted (Issue #754 refactor).
 */
function registerWsHandlers(): void {
  ws.onHealthUpdate((nodeId: string, health: NodeHealth) => {
    logger.debug('WebSocket health update:', nodeId, health)
    fleetStore.updateNodeHealth(nodeId, health)
  })

  ws.onNodeStatus((nodeId: string, status: string) => {
    logger.debug('WebSocket node status:', nodeId, status)
    fleetStore.updateNodeStatus(nodeId, status)
  })

  ws.onRemediationEvent((nodeId: string, event) => {
    logger.info('Remediation event:', nodeId, event)
    if (event.event_type === 'completed') {
      fleetStore.refreshNode(nodeId).catch(err => {
        logger.error('Failed to refresh node after remediation:', err)
      })
    }
  })

  ws.onServiceStatus((nodeId: string, data) => {
    logger.debug('Service status update:', nodeId, data)
  })

  ws.onBackupStatus((nodeId: string, backup) => {
    logger.info('Backup status update:', nodeId, backup)
    if (backup.status === 'completed') {
      logger.info(`Backup completed for node ${nodeId}`)
    } else if (backup.status === 'failed') {
      logger.error(`Backup failed for node ${nodeId}:`, backup.error)
    }
  })

  ws.onDeploymentStatus((nodeId: string, deployment) => {
    logger.info('Deployment status update:', nodeId, deployment)
    if (deployment.status === 'completed' || deployment.status === 'failed') {
      fleetStore.refreshNode(nodeId).catch(err => {
        logger.error('Failed to refresh node after deployment:', err)
      })
    }
  })

  ws.onRollbackEvent((nodeId: string, data) => {
    logger.info('Rollback event:', nodeId, data)
    if (data.event_type === 'completed') {
      fleetStore.refreshNode(nodeId).catch(err => {
        logger.error('Failed to refresh node after rollback:', err)
      })
    }
  })
}

onUnmounted(() => {
  ws.disconnect()
})

// Actions
async function refreshFleet(): Promise<void> {
  try {
    await fleetStore.fetchNodes()
  } catch (err) {
    logger.error('Failed to refresh fleet:', err)
  }
}

function handleNodeAction(action: string, nodeId: string): void {
  const node = fleetStore.getNode(nodeId)
  if (!node) return

  selectedNode.value = node

  switch (action) {
    case 'edit':
      openEditModal(node)
      break
    case 'delete':
      openDeleteConfirm()
      break
    case 'enroll':
      showEnrollDialog.value = true
      break
    case 'test':
      handleTestConnection(nodeId)
      break
    case 'roles':
      openRoleModal(node)
      break
    case 'events':
    case 'view':
    case 'certificate':
    case 'updates':
      openLifecyclePanel(node)
      break
    case 'services':
      openServicesPanel(node)
      break
    case 'decommission':
      showDecommissionModal.value = true
      break
    case 'reenroll':
      handleReenroll(nodeId)
      break
    case 'restart':
      handleRestart(nodeId)
      break
    default:
      logger.warn('Unknown action:', action)
  }
}

function openAddNodeModal(): void {
  editingNode.value = null
  showAddNodeModal.value = true
}

function openEditModal(node: SLMNode): void {
  editingNode.value = node
  showAddNodeModal.value = true
}

function closeAddNodeModal(): void {
  showAddNodeModal.value = false
  editingNode.value = null
}

async function handleNodeSaved(): Promise<void> {
  closeAddNodeModal()
  await refreshFleet()
}

function openDeleteConfirm(): void {
  showDeleteConfirm.value = true
}

function closeDeleteConfirm(): void {
  showDeleteConfirm.value = false
  selectedNode.value = null
}

async function confirmDelete(): Promise<void> {
  if (!selectedNode.value) return
  isDeleting.value = true
  try {
    await fleetStore.deleteNode(selectedNode.value.node_id)
    closeDeleteConfirm()
  } catch (err) {
    logger.error('Failed to delete node:', err)
    showToast(t('fleetOverview.deleteFailed', { message: fleetStore.error }), 'error')
  } finally {
    isDeleting.value = false
  }
}

async function handleTestConnection(nodeId: string): Promise<void> {
  connectionTest.reset()
  await connectionTest.testByNodeId(nodeId)
  showConnectionTestResult.value = true
}

function closeConnectionTestResult(): void {
  showConnectionTestResult.value = false
  connectionTest.reset()
}

function openRoleModal(node: SLMNode): void {
  selectedNodeForRoles.value = { id: node.node_id, hostname: node.hostname }
  showRoleModal.value = true
}

function closeRoleModal(): void {
  showRoleModal.value = false
  selectedNodeForRoles.value = null
}

function closeDecommissionModal(): void {
  showDecommissionModal.value = false
}

async function handleDecommissioned(): Promise<void> {
  showDecommissionModal.value = false
  selectedNode.value = null
  await refreshFleet()
}

function openLifecyclePanel(node: SLMNode): void {
  selectedNode.value = node
  showLifecyclePanel.value = true
}

function closeLifecyclePanel(): void {
  showLifecyclePanel.value = false
}

function openServicesPanel(node: SLMNode): void {
  selectedNode.value = node
  showServicesPanel.value = true
}

function closeServicesPanel(): void {
  showServicesPanel.value = false
}

const isRestarting = ref(false)

async function handleRestart(nodeId: string): Promise<void> {
  const node = fleetStore.getNode(nodeId)
  const hostname = node?.hostname || nodeId
  if (!confirm(t('fleetOverview.confirmReboot', { hostname }))) {
    return
  }

  isRestarting.value = true
  try {
    const result = await slmApi.rebootNode(nodeId)
    logger.info('Reboot initiated:', result.message)
    fleetStore.updateNodeStatus(nodeId, 'rebooting')
  } catch (err) {
    logger.error('Failed to reboot node:', err)
    showToast(t('fleetOverview.failedToReboot', { message: err instanceof Error ? err.message : t('fleetOverview.unknownError') }), 'error')
  } finally {
    isRestarting.value = false
  }
}

async function handleReenroll(nodeId: string): Promise<void> {
  const node = fleetStore.getNode(nodeId)
  const hostname = node?.hostname || nodeId
  if (!confirm(t('fleetOverview.confirmReenroll', { hostname }))) {
    return
  }

  try {
    const result = await rolesComposable.reenrollNode(nodeId)
    if (result.success) {
      logger.info('Node reset for re-enrollment:', nodeId)
      await refreshFleet()
    } else {
      showToast(t('fleetOverview.reenrollmentFailed', { message: result.message }), 'error')
    }
  } catch (err) {
    logger.error('Failed to re-enroll node:', err)
    showToast(t('fleetOverview.failedToReenroll', { message: err instanceof Error ? err.message : t('fleetOverview.unknownError') }), 'error')
  }
}

// Issue #3306: Node summary helpers for the details slide-over panel
function nodeStatusBadgeClass(status: string): string {
  switch (status) {
    case 'online':
    case 'healthy':
      return 'bg-autobot-pill-ok-bg text-autobot-pill-ok-fg'
    case 'degraded':
      return 'bg-autobot-pill-warn-bg text-autobot-pill-warn-fg'
    case 'error':
    case 'unhealthy':
      return 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg'
    default:
      return 'bg-autobot-pill-idle-bg text-autobot-pill-idle-fg'
  }
}

const formatLastSeen = formatCompactRelativeTime
</script>

<template>
  <div class="p-6">
    <!-- Header -->
    <div class="flex items-center justify-between mb-6">
      <div>
        <h1 class="text-2xl font-bold text-autobot-text-primary">{{ $t('fleetOverview.fleetOverview') }}</h1>
        <p class="text-sm text-autobot-text-tertiary mt-1 flex items-center gap-2">
          {{ $t('fleetOverview.realTimeHealthStatus') }}
          <!-- WebSocket Connection Indicator (Issue #754: aria) -->
          <span
            role="status"
            :aria-label="$t('fleetOverview.webSocketStatusAria', { status: ws.connected.value ? $t('fleetOverview.webSocketConnected') : ws.reconnecting.value ? $t('fleetOverview.webSocketReconnecting') : $t('fleetOverview.webSocketDisconnected') })"
            class="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-xs font-medium"
            :class="ws.connected.value
              ? 'bg-autobot-pill-ok-bg text-autobot-pill-ok-fg'
              : ws.reconnecting.value
                ? 'bg-autobot-pill-warn-bg text-autobot-pill-warn-fg'
                : 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg'"
          >
            <span
              class="w-1.5 h-1.5 rounded-full"
              aria-hidden="true"
              :class="ws.connected.value
                ? 'bg-autobot-dot-ok'
                : ws.reconnecting.value
                  ? 'bg-autobot-dot-warn animate-pulse'
                  : 'bg-autobot-dot-bad'"
            ></span>
            {{ ws.connected.value ? $t('fleetOverview.live') : ws.reconnecting.value ? $t('fleetOverview.webSocketReconnecting') : $t('fleetOverview.webSocketDisconnected') }}
          </span>
        </p>
      </div>
      <div class="flex items-center gap-3">
        <button
          @click="refreshFleet"
          :disabled="isLoading"
          :aria-label="$t('fleetOverview.refreshFleetDataAria')"
          class="btn btn-secondary flex items-center gap-2"
        >
          <svg :class="['w-4 h-4', isLoading ? 'animate-spin' : '']" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
          </svg>
          {{ $t('fleetOverview.refresh') }}
        </button>
        <button
          v-if="activeTab === 'nodes'"
          @click="openAddNodeModal"
          :aria-label="$t('fleetOverview.addNewNodeAria')"
          class="btn btn-primary flex items-center gap-2"
        >
          <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 4v16m8-8H4" />
          </svg>
          {{ $t('fleetOverview.addNode') }}
        </button>
      </div>
    </div>

    <!-- Tabs (Issue #754: ARIA tablist) -->
    <div class="border-b border-autobot-border mb-6">
      <nav class="-mb-px flex space-x-8" role="tablist" :aria-label="$t('fleetOverview.fleetViewTabsAria')">
        <button
          @click="navigateToTab('nodes')"
          role="tab"
          :aria-selected="activeTab === 'nodes'"
          aria-controls="tabpanel-nodes"
          :class="[
            'whitespace-nowrap pb-4 px-1 border-b-2 font-medium text-sm transition-colors',
            activeTab === 'nodes'
              ? 'border-autobot-primary text-autobot-primary'
              : 'border-transparent text-autobot-text-tertiary hover:text-autobot-text-secondary hover:border-autobot-border-strong'
          ]"
        >
          <div class="flex items-center gap-2">
            <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M5 12h14M5 12a2 2 0 01-2-2V6a2 2 0 012-2h14a2 2 0 012 2v4a2 2 0 01-2 2M5 12a2 2 0 00-2 2v4a2 2 0 002 2h14a2 2 0 002-2v-4a2 2 0 00-2-2" />
            </svg>
            {{ $t('fleetOverview.nodes') }}
          </div>
        </button>
        <button
          @click="navigateToTab('npu')"
          role="tab"
          :aria-selected="activeTab === 'npu'"
          aria-controls="tabpanel-npu"
          :class="[
            'whitespace-nowrap pb-4 px-1 border-b-2 font-medium text-sm transition-colors',
            activeTab === 'npu'
              ? 'border-autobot-primary text-autobot-primary'
              : 'border-transparent text-autobot-text-tertiary hover:text-autobot-text-secondary hover:border-autobot-border-strong'
          ]"
        >
          <div class="flex items-center gap-2">
            <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 3v2m6-2v2M9 19v2m6-2v2M5 9H3m2 6H3m18-6h-2m2 6h-2M7 19h10a2 2 0 002-2V7a2 2 0 00-2-2H7a2 2 0 00-2 2v10a2 2 0 002 2zM9 9h6v6H9V9z" />
            </svg>
            {{ $t('fleetOverview.nPUWorkers') }}
          </div>
        </button>
        <button
          @click="navigateToTab('infrastructure')"
          role="tab"
          :aria-selected="activeTab === 'infrastructure'"
          aria-controls="tabpanel-infrastructure"
          :class="[
            'whitespace-nowrap pb-4 px-1 border-b-2 font-medium text-sm transition-colors',
            activeTab === 'infrastructure'
              ? 'border-autobot-primary text-autobot-primary'
              : 'border-transparent text-autobot-text-tertiary hover:text-autobot-text-secondary hover:border-autobot-border-strong'
          ]"
        >
          <div class="flex items-center gap-2">
            <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19.428 15.428a2 2 0 00-1.022-.547l-2.387-.477a6 6 0 00-3.86.517l-.318.158a6 6 0 01-3.86.517L6.05 15.21a2 2 0 00-1.806.547M8 4h8l-1 1v5.172a2 2 0 00.586 1.414l5 5c1.26 1.26.367 3.414-1.415 3.414H4.828c-1.782 0-2.674-2.154-1.414-3.414l5-5A2 2 0 009 10.172V5L8 4z" />
            </svg>
            {{ $t('fleetOverview.infrastructure') }}
          </div>
        </button>
      </nav>
    </div>

    <!-- Nodes Tab Content -->
    <div v-show="activeTab === 'nodes'" id="tabpanel-nodes" role="tabpanel" :aria-label="$t('fleetOverview.nodesOverviewAria')">
      <FleetSummary class="mb-6" />

      <FleetIncompleteBanner />

      <!-- Node Grid -->
      <div v-if="nodes.length > 0" class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4" role="list" :aria-label="$t('fleetOverview.fleetNodesAria')">
        <NodeCard
          v-for="node in nodes"
          :key="node.node_id"
          :node="node"
          @action="handleNodeAction"
        />
      </div>

      <FleetEmptyState v-else-if="!isLoading" @add="openAddNodeModal" />

      <!-- Loading State -->
      <div v-if="isLoading && nodes.length === 0" class="flex items-center justify-center py-12" role="status" :aria-label="$t('fleetOverview.loadingFleetDataAria')">
        <div class="animate-spin w-8 h-8 border-4 border-autobot-primary border-t-transparent rounded-full"></div>
        <span class="sr-only">{{ $t('fleetOverview.loadingFleetData') }}</span>
      </div>
    </div>

    <!-- NPU Workers Tab Content -->
    <div v-show="activeTab === 'npu'" id="tabpanel-npu" role="tabpanel" :aria-label="$t('fleetOverview.nPUWorkersAria')">
      <NPUWorkersTab />
    </div>

    <!-- Infrastructure Tab Content -->
    <div v-show="activeTab === 'infrastructure'" id="tabpanel-infrastructure" role="tabpanel" :aria-label="$t('fleetOverview.infrastructureSetupAria')">
      <InfrastructureView />
    </div>

    <!-- Add/Edit Node Modal -->
    <AddNodeModal
      :visible="showAddNodeModal"
      :mode="editingNode ? 'edit' : 'add'"
      :existing-node="(editingNode as SLMNode | null)"
      @close="closeAddNodeModal"
      @added="handleNodeSaved"
      @updated="handleNodeSaved"
    />

    <!-- Delete Confirmation Modal (Issue #754: role=dialog) -->
    <BaseModal
      :model-value="showDeleteConfirm"
      :title="$t('fleetOverview.deleteNode')"
      size="sm"
      :close-on-overlay="!isDeleting"
      :close-on-esc="!isDeleting"
      :show-close="!isDeleting"
      :close-label="$t('fleetOverview.close')"
      @close="closeDeleteConfirm"
    >
      <template #subtitle>
        {{ $t('fleetOverview.thisActionCannotBe') }}
      </template>
      <p class="text-autobot-text-secondary mb-6">
        {{ $t('fleetOverview.areYouSureYou') }}
        <span class="font-medium">{{ selectedNode?.hostname }}</span>{{ $t('fleetOverview.allAssociatedDataWill') }}
      </p>
      <template #actions>
        <button @click="closeDeleteConfirm" :disabled="isDeleting" class="btn btn-secondary">{{ $t('fleetOverview.cancel') }}</button>
        <button @click="confirmDelete" :disabled="isDeleting" class="btn bg-autobot-error-solid text-(--text-on-error) hover:bg-(--color-error-solid-hover) disabled:opacity-50">
          {{ isDeleting ? $t('fleetOverview.deleting') : $t('fleetOverview.deleteNode') }}
        </button>
      </template>
    </BaseModal>

    <!-- Role Management Modal (Issue #779) -->
    <RoleManagementModal
      v-if="showRoleModal && selectedNodeForRoles"
      :node-id="selectedNodeForRoles.id"
      :hostname="selectedNodeForRoles.hostname"
      @close="closeRoleModal"
      @saved="refreshFleet"
    />

    <!-- Decommission Modal (Issue #1369) -->
    <DecommissionModal
      v-if="showDecommissionModal && selectedNode"
      :node="selectedNode"
      @close="closeDecommissionModal"
      @decommissioned="handleDecommissioned"
    />

    <EnrollNodeDialog v-if="showEnrollDialog && selectedNode" :node="selectedNode" @close="showEnrollDialog = false" />

    <!-- Connection Test Result Modal (Issue #754: role=dialog) -->
    <BaseModal
      :model-value="showConnectionTestResult"
      :title="connectionTestResult?.success ? $t('fleetOverview.connectionSuccessful') : $t('fleetOverview.connectionFailed')"
      size="sm"
      :close-label="$t('fleetOverview.close')"
      @close="closeConnectionTestResult"
    >
      <template #subtitle>
        {{ selectedNode?.hostname }}
      </template>
      <div v-if="connectionTestResult?.success" class="space-y-2 mb-6">
        <div v-if="connectionTestResult.latency_ms" class="flex justify-between text-sm">
          <span class="text-autobot-text-tertiary">{{ $t('fleetOverview.latency') }}</span>
          <span class="font-medium">{{ connectionTestResult.latency_ms }}ms</span>
        </div>
        <div v-if="connectionTestResult.message" class="text-sm text-autobot-text-secondary">
          {{ connectionTestResult.message }}
        </div>
      </div>
      <div v-else class="mb-6">
        <p class="text-sm text-autobot-error" role="alert">
          {{ connectionTestResult?.error || $t('fleetOverview.failedToConnectToNode') }}
        </p>
      </div>
      <template #actions>
        <button @click="closeConnectionTestResult" class="btn btn-primary">{{ $t('fleetOverview.close') }}</button>
      </template>
    </BaseModal>

    <!-- Lifecycle Panel: kit BaseDrawer (#14780) -->
    <BaseDrawer
      :model-value="showLifecyclePanel"
      :title="$t('fleetOverview.nodeDetails')"
      width="42rem"
      flush
      :close-label="$t('fleetOverview.closeNodeDetailsPanelAria')"
      @close="closeLifecyclePanel"
    >
      <template #subtitle>{{ selectedNode?.hostname }}</template>
      <!-- Issue #3306: Node summary section above event log -->
      <div v-if="selectedNode" class="border-b border-autobot-border px-6 py-4 bg-autobot-bg-secondary">
        <div class="flex items-center justify-between mb-3">
          <div>
            <p class="text-sm font-medium text-autobot-text-primary">{{ selectedNode.hostname }}</p>
            <p class="text-xs text-autobot-text-tertiary mt-0.5">{{ selectedNode.ip_address }}</p>
          </div>
          <span
            class="inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium capitalize"
            :class="nodeStatusBadgeClass(selectedNode.status)"
          >
            {{ selectedNode.status }}
          </span>
        </div>
        <div class="text-xs text-autobot-text-tertiary mb-3">
          {{ $t('fleetOverview.lastSeen') }}
          <span class="text-autobot-text-secondary font-medium">
            {{ formatLastSeen(selectedNode.health?.last_heartbeat ?? selectedNode.updated_at) }}
          </span>
        </div>
        <div v-if="selectedNode.health" class="grid grid-cols-3 gap-3 mb-3">
          <div class="rounded-md border border-autobot-border px-3 py-2 text-center">
            <p class="text-xs text-autobot-text-tertiary">{{ $t('fleetOverview.cpu') }}</p>
            <p class="text-sm font-semibold text-autobot-text-primary">{{ selectedNode.health.cpu_percent.toFixed(1) }}%</p>
          </div>
          <div class="rounded-md border border-autobot-border px-3 py-2 text-center">
            <p class="text-xs text-autobot-text-tertiary">{{ $t('fleetOverview.memory') }}</p>
            <p class="text-sm font-semibold text-autobot-text-primary">{{ selectedNode.health.memory_percent.toFixed(1) }}%</p>
          </div>
          <div class="rounded-md border border-autobot-border px-3 py-2 text-center">
            <p class="text-xs text-autobot-text-tertiary">{{ $t('fleetOverview.disk') }}</p>
            <p class="text-sm font-semibold text-autobot-text-primary">{{ selectedNode.health.disk_percent.toFixed(1) }}%</p>
          </div>
        </div>
        <div v-if="selectedNode.roles && selectedNode.roles.length > 0" class="flex flex-wrap gap-1.5">
          <span
            v-for="role in selectedNode.roles"
            :key="role"
            class="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-autobot-info-bg text-autobot-text-primary border border-autobot-primary-light"
          >
            {{ role }}
          </span>
        </div>
      </div>
      <NodeLifecyclePanel v-if="selectedNode" :node-id="selectedNode.node_id" @close="closeLifecyclePanel" />
    </BaseDrawer>

    <!-- Services Panel: kit BaseDrawer (#14780) -->
    <BaseDrawer
      :model-value="showServicesPanel"
      :title="$t('fleetOverview.services')"
      width="48rem"
      flush
      :close-label="$t('fleetOverview.closeServicesPanelAria')"
      @close="closeServicesPanel"
    >
      <template #subtitle>{{ selectedNode?.hostname }}</template>
      <NodeServicesPanel v-if="selectedNode" :node-id="selectedNode.node_id" :node-name="selectedNode.hostname" @close="closeServicesPanel" />
    </BaseDrawer>
  </div>
</template>
