<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * Deployments View
 *
 * Unified view for standard and blue-green deployments (Issue #726).
 */

import { ref, computed, onMounted, onUnmounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AddNodeModal from '@/components/AddNodeModal.vue'
import { useDeployRoles } from '@/composables/useDeployRoles'
import { useDeployTarget } from '@/composables/useDeployTarget'
import { deploymentStatusClass as getStatusClass, deploymentStatusIcon as getStatusIcon } from '@/utils/deploymentStatus'
import { useSlmApi } from '@/composables/useSlmApi'
import { useSlmWebSocket } from '@/composables/useSlmWebSocket'
import { useFleetStore } from '@/stores/fleet'
import { formatFleetDateTime } from '@/composables/useTimezone'
import { errorText } from '@/utils/errorText'
import type { Deployment, BlueGreenDeployment, BlueGreenDeploymentCreate, BlueGreenStatus, NodeRole } from '@/types/slm'
import { BaseAlert, BaseModal, useToast, createLogger, ownValue } from '@autobot/ui'
import { useI18n } from 'vue-i18n'
const { t } = useI18n()
const { showToast } = useToast()
const logger = createLogger('DeploymentsView')
const api = useSlmApi()
const ws = useSlmWebSocket()
const fleetStore = useFleetStore()
const { roles: deployRoles, rolesMayBeOld, loadRoles, toggled } = useDeployRoles()
const route = useRoute()
const router = useRouter()

// Role ownership map: role_name -> node_id (#1389)
const roleOwners = ref<Record<string, string>>({})

async function fetchRoleOwners(): Promise<void> {
  try {
    roleOwners.value = await api.getRoleOwners()
  } catch {
    logger.warn('Failed to fetch role owners')
  }
}

function getRoleOwnerHostname(roleName: string): string {
  const ownerId = ownValue(roleOwners.value, roleName, '')
  if (!ownerId) return ''
  const node = fleetStore.nodeList.find((n) => n.node_id === ownerId)
  return node ? node.hostname : ownerId
}

// Active tab — route-based
type DeployTab = 'standard' | 'blue-green'
function resolveTab(param: unknown): DeployTab {
  return param === 'blue-green' ? 'blue-green' : 'standard'
}
const activeTab = computed(() => resolveTab(route.params.tab))
function navigateToTab(tab: DeployTab): void {
  router.push({ name: 'deployments', params: { tab } })
}

// ===== STANDARD DEPLOYMENTS STATE =====
const deployments = ref<Deployment[]>([])
const isLoading = ref(false)
const showWizard = ref(false)
const isRetrying = ref<string | null>(null)
const isRetryingBg = ref<string | null>(null)
const isCancelling = ref<string | null>(null)
const isRollingBack = ref<string | null>(null)
const selectedDeployment = ref<Deployment | null>(null)
const showDetailsModal = ref(false)

// Rollback notification
const rollbackNotification = ref<{
  show: boolean
  nodeId: string
  deploymentId: string
  success: boolean
  message: string
}>({
  show: false,
  nodeId: '',
  deploymentId: '',
  success: false,
  message: '',
})

// New standard deployment form
const newDeployment = ref<{
  node_id: string
  roles: string[]
  force: boolean
}>({
  node_id: '',
  roles: [],
  force: false,
})
const isCreatingDeployment = ref(false)
const showAddNode = ref(false)
const { handleNodeAdded } = useDeployTarget(showWizard, newDeployment)

// Standard stats
const standardStats = computed(() => ({
  total: deployments.value.length,
  completed: deployments.value.filter(d => d.status === 'completed').length,
  inProgress: deployments.value.filter(d => d.status === 'in_progress').length,
  failed: deployments.value.filter(d => d.status === 'failed').length,
  rolledBack: deployments.value.filter(d => d.status === 'rolled_back').length,
}))

// ===== BLUE-GREEN DEPLOYMENTS STATE =====
const bgDeployments = ref<BlueGreenDeployment[]>([])
const isLoadingBg = ref(false)
const showBgCreateDialog = ref(false)
const isCreatingBg = ref(false)
const selectedBgDeployment = ref<BlueGreenDeployment | null>(null)
const showBgDetailsModal = ref(false)

// Eligible nodes for role borrowing
const eligibleNodes = ref<Array<{
  node_id: string
  hostname: string
  ip_address: string
  current_roles: string[]
  available_capacity: number
  status: string
}>>([])
const isLoadingEligible = ref(false)

// New blue-green deployment form
const newBgDeployment = ref<BlueGreenDeploymentCreate>({
  blue_node_id: '',
  green_node_id: '',
  roles: [],
  deployment_type: 'upgrade',
  auto_rollback: true,
  purge_on_complete: true,
})

// Available roles
const availableRoles = computed(() => deployRoles.value.map(r => r.name))

// Role categories with descriptions and compatibility info
const roleCategories = computed(() => {
  const roles = deployRoles.value
  const categories: Record<string, {
    label: string
    description: string
    roles: Array<{ name: string; description: string; dependencies: string[] }>
  }> = {
    core: {
      label: t('deploymentsView.categoryCoreLabel'),
      description: t('deploymentsView.categoryCoreDescription'),
      roles: [],
    },
    data: {
      label: t('deploymentsView.categoryDataLabel'),
      description: t('deploymentsView.categoryDataDescription'),
      roles: [],
    },
    application: {
      label: t('deploymentsView.categoryApplicationLabel'),
      description: t('deploymentsView.categoryApplicationDescription'),
      roles: [],
    },
    ai: {
      label: t('deploymentsView.categoryAiLabel'),
      description: t('deploymentsView.categoryAiDescription'),
      roles: [],
    },
    automation: {
      label: t('deploymentsView.categoryAutomationLabel'),
      description: t('deploymentsView.categoryAutomationDescription'),
      roles: [],
    },
    observability: {
      label: t('deploymentsView.categoryObservabilityLabel'),
      description: t('deploymentsView.categoryObservabilityDescription'),
      roles: [],
    },
    'remote-access': {
      label: t('deploymentsView.categoryRemoteAccessLabel'),
      description: t('deploymentsView.categoryRemoteAccessDescription'),
      roles: [],
    },
    infrastructure: {
      label: t('deploymentsView.categoryInfrastructureLabel'),
      description: t('deploymentsView.categoryInfrastructureDescription'),
      roles: [],
    },
  }

  for (const role of roles) {
    const category = ownValue(categories, role.category || 'core', null)
    if (category) {
      category.roles.push({
        name: role.name,
        description: role.description,
        dependencies: role.dependencies || [],
      })
    }
  }

  return categories
})

/** Blue-green statuses that mean "still running" (types/slm.ts BlueGreenStatus). */
const IN_FLIGHT_BG_STATUSES: BlueGreenStatus[] = [
  'borrowing',
  'deploying',
  'verifying',
  'switching',
  'active',
  'monitoring',
]

// Blue-green stats
const bgStats = computed(() => ({
  total: bgDeployments.value.length,
  // #13138: 'monitoring' is the post-deploy health-watch state
  // (services/blue_green.py:780, up to `post_deploy_monitor_duration` seconds).
  // It was in none of these buckets, so a deployment sitting in it vanished
  // from every tile.
  active: bgDeployments.value.filter(d => IN_FLIGHT_BG_STATUSES.includes(d.status)).length,
  completed: bgDeployments.value.filter(d => d.status === 'completed').length,
  failed: bgDeployments.value.filter(d => d.status === 'failed').length,
  rolledBack: bgDeployments.value.filter(d => d.status === 'rolled_back').length,
}))

// Node options for dropdowns
const nodeOptions = computed(() =>
  fleetStore.nodeList.map(node => ({
    value: node.node_id,
    label: `${node.hostname} (${node.ip_address}) - ${node.status}`,
    roles: node.roles,
  }))
)

// The dialog reads both again each time it opens: they may have changed since the page was loaded.
watch(showWizard, async (open) => {
  if (!open) return
  loadRoles()
  const read = await fleetStore.fetchNodes().then(() => true, (err) => (logger.warn('Failed to refresh nodes:', err), false))
  // A target chosen earlier may be gone; only a complete list says so.
  if (read && !fleetStore.incomplete && !fleetStore.getNode(newDeployment.value.node_id)) newDeployment.value.node_id = ''
})

// ===== LIFECYCLE =====
onMounted(async () => {
  await Promise.all([
    fetchDeployments(),
    fetchBgDeployments(),
    fleetStore.fetchNodes(),
    loadRoles(),
    fetchRoleOwners(),
  ])

  // Connect to WebSocket for real-time updates
  ws.connect()
  ws.subscribeAll()

  // Listen for deployment status updates
  ws.onDeploymentStatus((nodeId, data) => {
    logger.info('Deployment status update:', nodeId, data)
    fetchDeployments()
    fetchBgDeployments()
  })

  // Listen for rollback events
  ws.onRollbackEvent((nodeId, data) => {
    logger.info('Rollback event:', nodeId, data)
    rollbackNotification.value = {
      show: true,
      nodeId,
      deploymentId: data.deployment_id,
      success: data.success ?? false,
      message: data.message ?? t('deploymentsView.rollbackCompletedMessage'),
    }

    setTimeout(() => {
      rollbackNotification.value.show = false
    }, 5000)

    fetchDeployments()
    fetchBgDeployments()
  })
})

onUnmounted(() => {
  ws.disconnect()
})

// ===== STANDARD DEPLOYMENT METHODS =====
async function fetchDeployments(): Promise<void> {
  isLoading.value = true
  try {
    deployments.value = await api.getDeployments()
  } finally {
    isLoading.value = false
  }
}

async function handleRetry(deploymentId: string): Promise<void> {
  isRetrying.value = deploymentId
  try {
    await api.retryDeployment(deploymentId)
    await fetchDeployments()
  } catch (err) {
    logger.error('Failed to retry deployment:', err)
    showToast(t('deploymentsView.failedToRetryDeployment'), 'error')
  } finally {
    isRetrying.value = null
  }
}

async function handleCancel(deploymentId: string): Promise<void> {
  if (!confirm(t('deploymentsView.areYouSureYouWantToCancel'))) {
    return
  }

  isCancelling.value = deploymentId
  try {
    await api.cancelDeployment(deploymentId)
    await fetchDeployments()
  } catch (err) {
    logger.error('Failed to cancel deployment:', err)
    showToast(t('deploymentsView.failedToCancelDeployment'), 'error')
  } finally {
    isCancelling.value = null
  }
}

async function handleRollback(deploymentId: string): Promise<void> {
  if (!confirm(t('deploymentsView.areYouSureYouWantToRollback'))) {
    return
  }

  isRollingBack.value = deploymentId
  try {
    await api.rollbackDeployment(deploymentId)
    logger.info('Rollback initiated:', deploymentId)
    await fetchDeployments()
  } catch (err) {
    logger.error('Failed to rollback deployment:', err)
    showToast(t('deploymentsView.failedToRollbackDeployment'), 'error')
  } finally {
    isRollingBack.value = null
  }
}

function showDetails(deployment: Deployment): void {
  selectedDeployment.value = deployment
  showDetailsModal.value = true
}

function closeDetails(): void {
  showDetailsModal.value = false
  selectedDeployment.value = null
}

// ===== BLUE-GREEN DEPLOYMENT METHODS =====
async function fetchBgDeployments(): Promise<void> {
  isLoadingBg.value = true
  try {
    const response = await api.getBlueGreenDeployments()
    bgDeployments.value = response.deployments
  } catch (err) {
    logger.error('Failed to fetch blue-green deployments:', err)
  } finally {
    isLoadingBg.value = false
  }
}

async function fetchEligibleNodes(roles: string[]): Promise<void> {
  if (roles.length === 0) {
    eligibleNodes.value = []
    return
  }

  isLoadingEligible.value = true
  try {
    const response = await api.getEligibleNodes(roles)
    eligibleNodes.value = response.nodes
  } catch (err) {
    logger.error('Failed to fetch eligible nodes:', err)
    eligibleNodes.value = []
  } finally {
    isLoadingEligible.value = false
  }
}

async function handleCreateBgDeployment(): Promise<void> {
  if (!newBgDeployment.value.blue_node_id) {
    showToast(t('deploymentsView.pleaseSelectABlueSourceNode'), 'warning')
    return
  }
  if (!newBgDeployment.value.green_node_id) {
    showToast(t('deploymentsView.pleaseSelectAGreenTargetNode'), 'warning')
    return
  }
  if (newBgDeployment.value.roles.length === 0) {
    showToast(t('deploymentsView.pleaseSelectRoleToMigrate'), 'warning')
    return
  }

  isCreatingBg.value = true
  try {
    logger.info('Creating blue-green deployment:', newBgDeployment.value)
    await api.createBlueGreenDeployment(newBgDeployment.value)
    showBgCreateDialog.value = false
    resetBgForm()
    await fetchBgDeployments()
  } catch (err: unknown) {
    logger.error('Failed to create blue-green deployment:', err)
    const axiosError = err as { response?: { data?: { detail?: string }; status?: number } }
    const detail = axiosError?.response?.data?.detail || errorText(err)
    const status = axiosError?.response?.status
    if (status === 403) {
      showToast(t('deploymentsView.accessDeniedBlueGreenDeploymentsRequireAdmin'), 'error')
    } else {
      showToast(t('deploymentsView.failedToCreateBlueGreenDeployment', { detail }), 'error')
    }
  } finally {
    isCreatingBg.value = false
  }
}

async function handleBgSwitch(deploymentId: string): Promise<void> {
  if (!confirm(t('deploymentsView.areYouSureYouWantToSwitch'))) {
    return
  }

  try {
    await api.switchBlueGreenTraffic(deploymentId)
    await fetchBgDeployments()
  } catch (err) {
    logger.error('Failed to switch traffic:', err)
    showToast(t('deploymentsView.failedToSwitchTraffic'), 'error')
  }
}

async function handleBgRollback(deploymentId: string): Promise<void> {
  if (!confirm(t('deploymentsView.confirmRollbackToBlue'))) {
    return
  }

  try {
    await api.rollbackBlueGreen(deploymentId)
    await fetchBgDeployments()
  } catch (err) {
    logger.error('Failed to rollback:', err)
    showToast(t('deploymentsView.failedToRollback'), 'error')
  }
}

async function handleBgCancel(deploymentId: string): Promise<void> {
  if (!confirm(t('deploymentsView.areYouSureYouWantToCancel'))) {
    return
  }

  try {
    await api.cancelBlueGreen(deploymentId)
    await fetchBgDeployments()
  } catch (err) {
    logger.error('Failed to cancel deployment:', err)
    showToast(t('deploymentsView.failedToCancel'), 'error')
  }
}

async function handleBgRetry(deploymentId: string): Promise<void> {
  if (!confirm(t('deploymentsView.areYouSureYouWantToRetry'))) {
    return
  }

  isRetryingBg.value = deploymentId
  try {
    await api.retryBlueGreen(deploymentId)
    await fetchBgDeployments()
  } catch (err) {
    logger.error('Failed to retry deployment:', err)
    showToast(t('deploymentsView.failedToRetryDeployment'), 'error')
  } finally {
    isRetryingBg.value = null
  }
}

function resetBgForm(): void {
  newBgDeployment.value = {
    blue_node_id: '',
    green_node_id: '',
    roles: [],
    deployment_type: 'upgrade',
    auto_rollback: true,
    purge_on_complete: true,
  }
  eligibleNodes.value = []
}

function showBgDetails(deployment: BlueGreenDeployment): void {
  selectedBgDeployment.value = deployment
  showBgDetailsModal.value = true
}

function closeBgDetails(): void {
  showBgDetailsModal.value = false
  selectedBgDeployment.value = null
}

function toggleRole(role: NodeRole): void {
  const roles = newBgDeployment.value.roles as string[]
  const index = roles.indexOf(role)
  if (index >= 0) {
    roles.splice(index, 1)
  } else {
    roles.push(role)
  }
  fetchEligibleNodes(roles)
}

// ===== STANDARD DEPLOYMENT CREATE METHODS =====
async function handleCreateDeployment(): Promise<void> {
  if (!newDeployment.value.node_id) {
    showToast(t('deploymentsView.pleaseSelectATargetNode'), 'warning')
    return
  }
  if (newDeployment.value.roles.length === 0) {
    showToast(t('deploymentsView.pleaseSelectRoleToDeploy'), 'warning')
    return
  }

  isCreatingDeployment.value = true
  try {
    logger.info('Creating deployment:', {
      node_id: newDeployment.value.node_id,
      roles: newDeployment.value.roles,
      force: newDeployment.value.force,
    })
    await api.createDeployment({
      node_id: newDeployment.value.node_id,
      roles: newDeployment.value.roles as NodeRole[],
      force: newDeployment.value.force,
    })
    showWizard.value = false
    resetDeploymentForm()
    await fetchDeployments()
    fetchRoleOwners()
  } catch (err: unknown) {
    logger.error('Failed to create deployment:', err)
    const axiosError = err as { response?: { data?: { detail?: string } } }
    const detail = axiosError?.response?.data?.detail || errorText(err)
    showToast(t('deploymentsView.failedToCreateDeployment', { detail }), 'error')
  } finally {
    isCreatingDeployment.value = false
  }
}

function resetDeploymentForm(): void {
  newDeployment.value = {
    node_id: '',
    roles: [],
    force: false,
  }
}

function toggleDeploymentRole(role: string): void {
  if (isCreatingDeployment.value) return
  newDeployment.value.roles = toggled(newDeployment.value.roles, role)
}

// ===== SHARED HELPERS =====
function getNodeHostname(nodeId: string): string {
  const node = fleetStore.getNode(nodeId)
  return node?.hostname || nodeId
}
</script>

<template>
  <div class="p-6">
    <!-- Rollback Notification Toast -->
    <Transition
      enter-active-class="transition duration-300 ease-out"
      enter-from-class="opacity-0 translate-y-2"
      enter-to-class="opacity-100 translate-y-0"
      leave-active-class="transition duration-200 ease-in"
      leave-from-class="opacity-100 translate-y-0"
      leave-to-class="opacity-0 translate-y-2"
    >
      <div
        v-if="rollbackNotification.show"
        class="fixed top-4 right-4 z-50 max-w-md"
      >
        <BaseAlert
          :variant="rollbackNotification.success ? 'success' : 'error'"
          :title="rollbackNotification.success ? $t('deploymentsView.rollbackCompleted') : $t('deploymentsView.rollbackFailed')"
          :message="rollbackNotification.message"
          dismissible
          :dismiss-label="$t('deploymentsView.close')"
          @dismiss="rollbackNotification.show = false"
        />
      </div>
    </Transition>

    <!-- Header -->
    <div class="flex items-center justify-between mb-6">
      <div>
        <h1 class="text-2xl font-bold text-autobot-text-primary">{{ $t('deploymentsView.deployments') }}</h1>
        <p class="text-sm text-autobot-text-tertiary mt-1">
          {{ $t('deploymentsView.deployAndManageRoles') }}
        </p>
      </div>
      <div class="flex items-center gap-3">
        <button
          @click="activeTab === 'standard' ? fetchDeployments() : fetchBgDeployments()"

          :disabled="isLoading || isLoadingBg"
          class="btn btn-secondary flex items-center gap-2"
        >
          <svg
            :class="['w-4 h-4', (isLoading || isLoadingBg) ? 'animate-spin' : '']"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path
              stroke-linecap="round"
              stroke-linejoin="round"
              stroke-width="2"
              d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15"
            />
          </svg>
          {{ $t('deploymentsView.refresh') }}
        </button>
        <button
          v-if="activeTab === 'standard'"
          @click="showWizard = true"
          class="btn btn-primary flex items-center gap-2"
        >
          <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 4v16m8-8H4" />
          </svg>
          {{ $t('deploymentsView.newDeployment') }}
        </button>
        <button
          v-else
          @click="showBgCreateDialog = true"
          class="btn btn-primary flex items-center gap-2"
        >
          <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 4v16m8-8H4" />
          </svg>
          {{ $t('deploymentsView.newBlueGreen') }}
        </button>
      </div>
    </div>

    <!-- Tabs -->
    <div class="border-b border-autobot-border mb-6">
      <nav class="flex gap-8">
        <button
          @click="navigateToTab('standard')"
          :class="[
            'py-4 px-1 text-sm font-medium border-b-2 transition-colors',
            activeTab === 'standard'
              ? 'border-autobot-primary text-autobot-primary'
              : 'border-transparent text-autobot-text-tertiary hover:text-autobot-text-secondary hover:border-autobot-border-strong'
          ]"
        >
          {{ $t('deploymentsView.standardDeployments') }}
          <span class="ml-2 px-2 py-0.5 text-xs font-medium rounded-full bg-autobot-pill-idle-bg text-autobot-pill-idle-fg">
            {{ standardStats.total }}
          </span>
        </button>
        <button
          @click="navigateToTab('blue-green')"
          :class="[
            'py-4 px-1 text-sm font-medium border-b-2 transition-colors',
            activeTab === 'blue-green'
              ? 'border-autobot-primary text-autobot-primary'
              : 'border-transparent text-autobot-text-tertiary hover:text-autobot-text-secondary hover:border-autobot-border-strong'
          ]"
        >
          {{ $t('deploymentsView.blueGreenDeployments') }}
          <span class="ml-2 px-2 py-0.5 text-xs font-medium rounded-full bg-autobot-pill-idle-bg text-autobot-pill-idle-fg">
            {{ bgStats.total }}
          </span>
        </button>
      </nav>
    </div>

    <!-- ===== STANDARD TAB ===== -->
    <div v-show="activeTab === 'standard'">
      <!-- Summary Stats -->
      <div class="grid grid-cols-2 md:grid-cols-5 gap-4 mb-6">
        <div class="card p-4">
          <div class="flex items-center justify-between">
            <div>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('deploymentsView.total') }}</p>
              <p class="text-2xl font-bold text-autobot-text-primary">{{ standardStats.total }}</p>
            </div>
            <div class="w-10 h-10 rounded-full bg-autobot-bg-tertiary flex items-center justify-center">
              <svg class="w-5 h-5 text-autobot-text-secondary" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2" />
              </svg>
            </div>
          </div>
        </div>

        <div class="card p-4">
          <div class="flex items-center justify-between">
            <div>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('deploymentsView.completed') }}</p>
              <p class="text-2xl font-bold text-autobot-success">{{ standardStats.completed }}</p>
            </div>
            <div class="w-10 h-10 rounded-full bg-autobot-pill-ok-bg flex items-center justify-center">
              <svg class="w-5 h-5 text-autobot-success" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
              </svg>
            </div>
          </div>
        </div>

        <div class="card p-4">
          <div class="flex items-center justify-between">
            <div>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('deploymentsView.inProgress') }}</p>
              <p class="text-2xl font-bold text-autobot-text-link">{{ standardStats.inProgress }}</p>
            </div>
            <div class="w-10 h-10 rounded-full bg-autobot-pill-info-bg flex items-center justify-center">
              <svg class="w-5 h-5 text-autobot-text-link" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z" />
              </svg>
            </div>
          </div>
        </div>

        <div class="card p-4">
          <div class="flex items-center justify-between">
            <div>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('deploymentsView.failed') }}</p>
              <p class="text-2xl font-bold text-autobot-error">{{ standardStats.failed }}</p>
            </div>
            <div class="w-10 h-10 rounded-full bg-autobot-pill-bad-bg flex items-center justify-center">
              <svg class="w-5 h-5 text-autobot-pill-bad-fg" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10 14l2-2m0 0l2-2m-2 2l-2-2m2 2l2 2m7-2a9 9 0 11-18 0 9 9 0 0118 0z" />
              </svg>
            </div>
          </div>
        </div>

        <div class="card p-4">
          <div class="flex items-center justify-between">
            <div>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('deploymentsView.rolledBack') }}</p>
              <p class="text-2xl font-bold text-autobot-warning">{{ standardStats.rolledBack }}</p>
            </div>
            <div class="w-10 h-10 rounded-full bg-autobot-pill-warn-bg flex items-center justify-center">
              <svg class="w-5 h-5 text-autobot-warning" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M3 10h10a8 8 0 018 8v2M3 10l6 6m-6-6l6-6" />
              </svg>
            </div>
          </div>
        </div>
      </div>

      <!-- Standard Deployments Table -->
      <div class="card overflow-hidden">
        <div class="px-6 py-4 border-b border-autobot-border">
          <h2 class="text-lg font-semibold">{{ $t('deploymentsView.recentDeployments') }}</h2>
        </div>
        <div class="overflow-x-auto">
          <table class="min-w-full divide-y divide-autobot-border">
            <thead class="bg-autobot-bg-secondary">
              <tr>
                <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('deploymentsView.status') }}</th>
                <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('deploymentsView.node') }}</th>
                <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('deploymentsView.roles') }}</th>
                <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('deploymentsView.started') }}</th>
                <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('deploymentsView.completed') }}</th>
                <th class="px-6 py-3 text-right text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('deploymentsView.actions') }}</th>
              </tr>
            </thead>
            <tbody class="bg-autobot-bg-secondary divide-y divide-autobot-border">
              <tr v-for="deployment in deployments" :key="deployment.deployment_id" class="hover:bg-autobot-bg-hover">
                <td class="px-6 py-4 whitespace-nowrap">
                  <div class="flex items-center gap-2">
                    <svg
                      class="w-5 h-5"
                      :class="{
                        'text-autobot-success': deployment.status === 'completed',
                        'text-autobot-text-link': deployment.status === 'in_progress',
                        'text-autobot-warning': deployment.status === 'pending' || deployment.status === 'rolled_back',
                        'text-autobot-error': deployment.status === 'failed',
                      }"
                      fill="none"
                      stroke="currentColor"
                      viewBox="0 0 24 24"
                    >
                      <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" :d="getStatusIcon(deployment.status)" />
                    </svg>
                    <span :class="['px-2 py-1 text-xs font-medium rounded-full', getStatusClass(deployment.status)]">
                      {{ deployment.status.replaceAll('_', ' ') }}
                    </span>
                  </div>
                </td>
                <td class="px-6 py-4 whitespace-nowrap text-sm font-medium text-autobot-text-primary">
                  {{ deployment.node_id }}
                </td>
                <td class="px-6 py-4 whitespace-nowrap">
                  <div class="flex flex-wrap gap-1">
                    <span
                      v-for="role in deployment.roles"
                      :key="role"
                      class="px-2 py-0.5 text-xs font-medium bg-autobot-primary-bg text-autobot-primary-hover rounded-sm"
                    >
                      {{ role }}
                    </span>
                  </div>
                </td>
                <td class="px-6 py-4 whitespace-nowrap text-sm text-autobot-text-tertiary">
                  {{ formatFleetDateTime(deployment.started_at, '-') }}
                </td>
                <td class="px-6 py-4 whitespace-nowrap text-sm text-autobot-text-tertiary">
                  {{ formatFleetDateTime(deployment.completed_at, '-') }}
                </td>
                <td class="px-6 py-4 whitespace-nowrap text-right text-sm">
                  <div class="flex items-center justify-end gap-2">
                    <button
                      @click="showDetails(deployment)"
                      class="text-autobot-text-secondary hover:text-autobot-text-primary"
                      :title="$t('deploymentsView.viewDetails')"
                    >
                      <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 12a3 3 0 11-6 0 3 3 0 016 0z" />
                        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M2.458 12C3.732 7.943 7.523 5 12 5c4.478 0 8.268 2.943 9.542 7-1.274 4.057-5.064 7-9.542 7-4.477 0-8.268-2.943-9.542-7z" />
                      </svg>
                    </button>

                    <button
                      v-if="deployment.status === 'in_progress'"
                      @click="handleCancel(deployment.deployment_id)"
                      :disabled="isCancelling === deployment.deployment_id"
                      class="text-autobot-error hover:underline disabled:opacity-50"
                      :title="$t('deploymentsView.cancelDeployment')"
                    >
                      <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12" />
                      </svg>
                    </button>

                    <button
                      v-if="deployment.status === 'failed'"
                      @click="handleRetry(deployment.deployment_id)"
                      :disabled="isRetrying === deployment.deployment_id"
                      class="text-autobot-text-link hover:text-(--text-link-hover) disabled:opacity-50"
                      :title="$t('deploymentsView.retryDeployment')"
                    >
                      <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
                      </svg>
                    </button>

                    <button
                      v-if="deployment.status === 'completed'"
                      @click="handleRollback(deployment.deployment_id)"
                      :disabled="isRollingBack === deployment.deployment_id"
                      class="rounded-sm text-autobot-warning hover:bg-autobot-pill-warn-bg disabled:opacity-50"
                      :title="$t('deploymentsView.rollbackDeployment')"
                    >
                      <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M3 10h10a8 8 0 018 8v2M3 10l6 6m-6-6l6-6" />
                      </svg>
                    </button>
                  </div>
                </td>
              </tr>
              <tr v-if="deployments.length === 0 && !isLoading">
                <td colspan="6" class="px-6 py-12 text-center text-autobot-text-tertiary">
                  <svg class="w-12 h-12 mx-auto text-autobot-text-tertiary mb-3" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2" />
                  </svg>
                  <p>{{ $t('deploymentsView.noDeploymentsYetClick') }}</p>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <div v-if="isLoading" class="flex items-center justify-center py-12">
        <div class="animate-spin w-8 h-8 border-4 border-autobot-primary border-t-transparent rounded-full"></div>
      </div>
    </div>

    <!-- ===== BLUE-GREEN TAB ===== -->
    <div v-show="activeTab === 'blue-green'">
      <!-- Blue-Green Stats -->
      <div class="grid grid-cols-2 md:grid-cols-5 gap-4 mb-6">
        <div class="card p-4">
          <div class="flex items-center justify-between">
            <div>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('deploymentsView.total') }}</p>
              <p class="text-2xl font-bold text-autobot-text-primary">{{ bgStats.total }}</p>
            </div>
            <div class="w-10 h-10 rounded-full bg-autobot-bg-tertiary flex items-center justify-center">
              <svg class="w-5 h-5 text-autobot-text-secondary" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8 7h12m0 0l-4-4m4 4l-4 4m0 6H4m0 0l4 4m-4-4l4-4" />
              </svg>
            </div>
          </div>
        </div>

        <div class="card p-4">
          <div class="flex items-center justify-between">
            <div>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('deploymentsView.active') }}</p>
              <p class="text-2xl font-bold text-autobot-text-link">{{ bgStats.active }}</p>
            </div>
            <div class="w-10 h-10 rounded-full bg-autobot-pill-info-bg flex items-center justify-center">
              <svg class="w-5 h-5 text-autobot-text-link" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z" />
              </svg>
            </div>
          </div>
        </div>

        <div class="card p-4">
          <div class="flex items-center justify-between">
            <div>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('deploymentsView.completed') }}</p>
              <p class="text-2xl font-bold text-autobot-success">{{ bgStats.completed }}</p>
            </div>
            <div class="w-10 h-10 rounded-full bg-autobot-pill-ok-bg flex items-center justify-center">
              <svg class="w-5 h-5 text-autobot-success" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
              </svg>
            </div>
          </div>
        </div>

        <div class="card p-4">
          <div class="flex items-center justify-between">
            <div>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('deploymentsView.failed') }}</p>
              <p class="text-2xl font-bold text-autobot-error">{{ bgStats.failed }}</p>
            </div>
            <div class="w-10 h-10 rounded-full bg-autobot-pill-bad-bg flex items-center justify-center">
              <svg class="w-5 h-5 text-autobot-pill-bad-fg" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10 14l2-2m0 0l2-2m-2 2l-2-2m2 2l2 2m7-2a9 9 0 11-18 0 9 9 0 0118 0z" />
              </svg>
            </div>
          </div>
        </div>

        <div class="card p-4">
          <div class="flex items-center justify-between">
            <div>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('deploymentsView.rolledBack') }}</p>
              <p class="text-2xl font-bold text-autobot-warning">{{ bgStats.rolledBack }}</p>
            </div>
            <div class="w-10 h-10 rounded-full bg-autobot-pill-warn-bg flex items-center justify-center">
              <svg class="w-5 h-5 text-autobot-warning" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M3 10h10a8 8 0 018 8v2M3 10l6 6m-6-6l6-6" />
              </svg>
            </div>
          </div>
        </div>
      </div>

      <!-- Blue-Green Deployments Table -->
      <div class="card overflow-hidden">
        <div class="px-6 py-4 border-b border-autobot-border">
          <h2 class="text-lg font-semibold">{{ $t('deploymentsView.blueGreenDeployments') }}</h2>
        </div>
        <div class="overflow-x-auto">
          <table class="min-w-full divide-y divide-autobot-border">
            <thead class="bg-autobot-bg-secondary">
              <tr>
                <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('deploymentsView.status') }}</th>
                <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('deploymentsView.blueNode') }}</th>
                <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('deploymentsView.greenNode') }}</th>
                <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('deploymentsView.roles') }}</th>
                <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('deploymentsView.progress') }}</th>
                <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('deploymentsView.started') }}</th>
                <th class="px-6 py-3 text-right text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('deploymentsView.actions') }}</th>
              </tr>
            </thead>
            <tbody class="bg-autobot-bg-secondary divide-y divide-autobot-border">
              <tr v-for="deployment in bgDeployments" :key="deployment.bg_deployment_id" class="hover:bg-autobot-bg-hover">
                <td class="px-6 py-4 whitespace-nowrap">
                  <span :class="['px-2 py-1 text-xs font-medium rounded-full', getStatusClass(deployment.status)]">
                    {{ deployment.status.replaceAll('_', ' ') }}
                  </span>
                </td>
                <td class="px-6 py-4 whitespace-nowrap">
                  <div class="flex items-center gap-2">
                    <div class="w-3 h-3 rounded-full bg-autobot-primary"></div>
                    <span class="text-sm font-medium text-autobot-text-primary">{{ getNodeHostname(deployment.blue_node_id) }}</span>
                  </div>
                </td>
                <td class="px-6 py-4 whitespace-nowrap">
                  <div class="flex items-center gap-2">
                    <div class="w-3 h-3 rounded-full bg-autobot-dot-ok"></div>
                    <span class="text-sm font-medium text-autobot-text-primary">{{ getNodeHostname(deployment.green_node_id) }}</span>
                  </div>
                </td>
                <td class="px-6 py-4">
                  <div class="flex flex-wrap gap-1">
                    <span
                      v-for="role in deployment.blue_roles"
                      :key="role"
                      class="px-2 py-0.5 text-xs font-medium bg-autobot-primary-bg text-autobot-primary-hover rounded-sm"
                    >
                      {{ role }}
                    </span>
                  </div>
                </td>
                <td class="px-6 py-4 whitespace-nowrap">
                  <div class="flex items-center gap-2">
                    <div class="w-24 bg-autobot-bg-active rounded-full h-2">
                      <div
                        class="bg-autobot-primary h-2 rounded-full transition-all"
                        :style="{ width: `${deployment.progress_percent}%` }"
                      ></div>
                    </div>
                    <span class="text-xs text-autobot-text-tertiary">{{ deployment.progress_percent }}%</span>
                  </div>
                </td>
                <td class="px-6 py-4 whitespace-nowrap text-sm text-autobot-text-tertiary">
                  {{ formatFleetDateTime(deployment.started_at, '-') }}
                </td>
                <td class="px-6 py-4 whitespace-nowrap text-right">
                  <div class="flex items-center justify-end gap-2">
                    <button
                      @click="showBgDetails(deployment)"
                      class="text-autobot-text-secondary hover:text-autobot-text-primary"
                      :title="$t('deploymentsView.viewDetails')"
                    >
                      <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 12a3 3 0 11-6 0 3 3 0 016 0z" />
                        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M2.458 12C3.732 7.943 7.523 5 12 5c4.478 0 8.268 2.943 9.542 7-1.274 4.057-5.064 7-9.542 7-4.477 0-8.268-2.943-9.542-7z" />
                      </svg>
                    </button>

                    <button
                      v-if="deployment.status === 'verifying'"
                      @click="handleBgSwitch(deployment.bg_deployment_id)"
                      class="rounded-sm text-autobot-success hover:bg-autobot-pill-ok-bg"
                      :title="$t('deploymentsView.switchToGreen2')"
                    >
                      <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M14 5l7 7m0 0l-7 7m7-7H3" />
                      </svg>
                    </button>

                    <button
                      v-if="deployment.status === 'active'"
                      @click="handleBgRollback(deployment.bg_deployment_id)"
                      class="rounded-sm text-autobot-warning hover:bg-autobot-pill-warn-bg"
                      :title="$t('deploymentsView.rollbackToBlue')"
                    >
                      <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M3 10h10a8 8 0 018 8v2M3 10l6 6m-6-6l6-6" />
                      </svg>
                    </button>

                    <button
                      v-if="['pending', 'borrowing', 'deploying'].includes(deployment.status)"
                      @click="handleBgCancel(deployment.bg_deployment_id)"
                      class="text-autobot-error hover:underline"
                      :title="$t('deploymentsView.cancel')"
                    >
                      <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12" />
                      </svg>
                    </button>

                    <button
                      v-if="deployment.status === 'failed'"
                      @click="handleBgRetry(deployment.bg_deployment_id)"
                      :disabled="isRetryingBg === deployment.bg_deployment_id"
                      class="text-autobot-text-link hover:text-(--text-link-hover) disabled:opacity-50"
                      :title="$t('deploymentsView.retryDeployment')"
                    >
                      <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
                      </svg>
                    </button>
                  </div>
                </td>
              </tr>
              <tr v-if="bgDeployments.length === 0 && !isLoadingBg">
                <td colspan="7" class="px-6 py-12 text-center text-autobot-text-tertiary">
                  <svg class="w-12 h-12 mx-auto text-autobot-text-tertiary mb-3" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8 7h12m0 0l-4-4m4 4l-4 4m0 6H4m0 0l4 4m-4-4l4-4" />
                  </svg>
                  <p>{{ $t('deploymentsView.noBlueGreenDeployments') }}</p>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <div v-if="isLoadingBg" class="flex items-center justify-center py-12">
        <div class="animate-spin w-8 h-8 border-4 border-autobot-primary border-t-transparent rounded-full"></div>
      </div>
    </div>

    <!-- Standard Deployment Wizard Dialog -->
    <BaseModal
      :locked="isCreatingDeployment"
      v-model="showWizard"
      :title="$t('deploymentsView.newDeployment')"
      width="32rem"
      :close-label="$t('deploymentsView.close')"
    >
      <template #subtitle>
        {{ $t('deploymentsView.deployRolesToA') }}
      </template>
      <div class="space-y-4">
        <!-- Node Selection -->
        <div>
          <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('deploymentsView.targetNode') }}</label>
          <select
            v-model="newDeployment.node_id" :disabled="isCreatingDeployment"
            class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-primary focus:border-autobot-primary"
          >
            <option value="">{{ $t('deploymentsView.selectANode') }}</option>
            <option v-for="opt in nodeOptions" :key="opt.value" :value="opt.value">
              {{ opt.label }}
            </option>
          </select>
          <button type="button" data-testid="deploy-add-node" :disabled="isCreatingDeployment" class="mt-2 text-sm text-autobot-text-link hover:underline disabled:opacity-50" @click="showAddNode = true">
            {{ $t('fleetOverview.addNode') }}
          </button>
        </div>

        <!-- Node Info (if selected) -->
        <div v-if="newDeployment.node_id" class="bg-autobot-bg-secondary rounded-lg p-3">
          <p class="text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('deploymentsView.currentRoles') }}</p>
          <div class="flex flex-wrap gap-1">
            <span
              v-for="role in (nodeOptions.find(n => n.value === newDeployment.node_id)?.roles || [])"
              :key="role"
              class="px-2 py-0.5 text-xs font-medium bg-autobot-pill-idle-bg text-autobot-pill-idle-fg rounded-sm"
            >
              {{ role }}
            </span>
            <span v-if="(nodeOptions.find(n => n.value === newDeployment.node_id)?.roles || []).length === 0" class="text-xs text-autobot-text-tertiary">
              {{ $t('deploymentsView.noRolesAssigned') }}
            </span>
          </div>
        </div>

        <!-- Roles Selection by Category -->
        <div>
          <label class="block text-sm font-medium text-autobot-text-secondary mb-2">{{ $t('deploymentsView.rolesToDeploy') }}</label>
          <BaseAlert v-if="rolesMayBeOld" variant="warning" size="compact" class="mb-2" data-testid="roles-may-be-old" :message="$t('deploymentsView.roleListMayBeOld')" />
          <p v-if="availableRoles.length === 0" class="text-sm text-autobot-text-tertiary">
            {{ $t('deploymentsView.loadingAvailableRoles') }}
          </p>
          <div v-else :aria-disabled="isCreatingDeployment" :class="['space-y-3', { 'pointer-events-none opacity-50': isCreatingDeployment }]">
            <template v-for="(category, _catKey) in roleCategories" :key="_catKey">
              <div v-if="category.roles.length > 0" class="border border-autobot-border rounded-lg overflow-hidden">
                <!-- Category Header -->
                <div class="bg-autobot-bg-secondary px-3 py-2 border-b border-autobot-border">
                  <div class="flex items-center justify-between">
                    <span class="text-sm font-medium text-autobot-text-primary">{{ category.label }}</span>
                    <span class="text-xs text-autobot-text-tertiary">{{ category.description }}</span>
                  </div>
                </div>
                <!-- Category Roles -->
                <div class="p-3 space-y-2">
                  <div
                    v-for="role in category.roles"
                    :key="role.name"
                    @click="toggleDeploymentRole(role.name)"
                    :class="[
                      'flex items-start gap-3 p-2 rounded-md cursor-pointer transition-colors',
                      newDeployment.roles.includes(role.name)
                        ? 'bg-autobot-primary-bg border border-autobot-primary-light'
                        : 'hover:bg-autobot-bg-hover border border-transparent'
                    ]"
                  >
                    <!-- Checkbox -->
                    <div :class="[
                      'w-5 h-5 rounded-sm shrink-0 flex items-center justify-center mt-0.5',
                      newDeployment.roles.includes(role.name)
                        ? 'bg-autobot-primary'
                        : 'border-2 border-autobot-border-strong'
                    ]">
                      <svg
                        v-if="newDeployment.roles.includes(role.name)"
                        class="w-3 h-3 text-white"
                        fill="none"
                        stroke="currentColor"
                        viewBox="0 0 24 24"
                      >
                        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="3" d="M5 13l4 4L19 7" />
                      </svg>
                    </div>
                    <!-- Role Info -->
                    <div class="flex-1 min-w-0">
                      <div class="flex items-center gap-2">
                        <span :class="[
                          'text-sm font-medium',
                          newDeployment.roles.includes(role.name) ? 'text-autobot-primary-hover' : 'text-autobot-text-primary'
                        ]">
                          {{ role.name }}
                        </span>
                        <!-- Dependencies Badge -->
                        <span
                          v-if="role.dependencies.length > 0"
                          class="px-1.5 py-0.5 text-xs bg-autobot-pill-warn-bg text-autobot-pill-warn-fg rounded-sm"
                          :title="'Requires: ' + role.dependencies.join(', ')"
                        >{{ $t('deploymentsView.needsValue0', { value0: role.dependencies.join(', ') }) }}</span>
                        <!-- Current Owner Badge (#1389) -->
                        <span
                          v-if="getRoleOwnerHostname(role.name) && roleOwners[role.name] !== newDeployment.node_id"
                          class="px-1.5 py-0.5 text-xs bg-autobot-pill-warn-bg text-autobot-pill-warn-fg rounded-sm"
                          :title="'Currently deployed on ' + getRoleOwnerHostname(role.name)"
                        >
                          on {{ getRoleOwnerHostname(role.name) }}
                        </span>
                      </div>
                      <p class="text-xs text-autobot-text-tertiary mt-0.5">{{ role.description }}</p>
                    </div>
                  </div>
                </div>
              </div>
            </template>
          </div>
        </div>

        <!-- Selected Roles Summary -->
        <BaseAlert v-if="newDeployment.roles.length > 0" variant="success" size="compact" :icon="false">
          <p class="text-sm font-medium mb-1">{{ $t('deploymentsView.selectedRolesCount', { count: newDeployment.roles.length }) }}</p>
          <div class="flex flex-wrap gap-1">
            <span
              v-for="role in newDeployment.roles"
              :key="role"
              class="px-2 py-0.5 text-xs font-medium bg-autobot-pill-ok-bg text-autobot-pill-ok-fg rounded-sm"
            >
              {{ role }}
            </span>
          </div>
        </BaseAlert>

        <!-- Force Option -->
        <div class="flex items-center gap-2">
          <input
            type="checkbox"
            id="force-deploy"
            v-model="newDeployment.force" :disabled="isCreatingDeployment"
            class="w-4 h-4 text-autobot-primary border-autobot-border-strong rounded-sm focus:ring-autobot-primary"
          />
          <label for="force-deploy" class="text-sm text-autobot-text-secondary">{{ $t('deploymentsView.forceDeploymentSkipChecksAndRedeploy') }}</label>
        </div>

        <!-- Info Box -->
        <BaseAlert variant="info" size="compact" :message="$t('deploymentsView.thisWillDeployTheSelectedRoles')" />
      </div>
      <template #actions>
        <button
          @click="showWizard = false; resetDeploymentForm()"
          :disabled="isCreatingDeployment"
          class="px-4 py-2 text-sm font-medium text-autobot-text-secondary bg-autobot-bg-tertiary rounded-md hover:bg-autobot-bg-active"
        >{{ $t('deploymentsView.cancel') }}</button>
        <button
          @click="handleCreateDeployment"
          :disabled="!newDeployment.node_id || newDeployment.roles.length === 0 || isCreatingDeployment"
          class="px-4 py-2 text-sm font-medium text-autobot-text-on-primary bg-autobot-primary rounded-md hover:bg-autobot-primary-hover disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2"
        >
          <div v-if="isCreatingDeployment" class="animate-spin w-4 h-4 border-2 border-white border-t-transparent rounded-full"></div>{{ $t('deploymentsView.startDeployment') }}</button>
      </template>
    </BaseModal>

    <!-- Mounted when asked, so it paints above the deploy dialog -->
    <AddNodeModal v-if="showAddNode" visible @close="showAddNode = false" @added="handleNodeAdded" />

    <!-- Blue-Green Create Dialog -->
    <BaseModal
      :close-on-esc="!isCreatingBg"
      v-model="showBgCreateDialog"
      :title="$t('deploymentsView.newBlueGreenDeployment')"
      width="32rem"
      :close-label="$t('deploymentsView.close')"
    >
      <template #subtitle>
        {{ $t('deploymentsView.deployRolesFromBlueSourceTo') }}
      </template>
      <div class="space-y-4">
        <!-- Blue Node Selection -->
        <div>
          <label class="block text-sm font-medium text-autobot-text-secondary mb-1">
            <span class="flex items-center gap-2">
              <div class="w-3 h-3 rounded-full bg-autobot-primary"></div>{{ $t('deploymentsView.blueNodeSource') }}</span>
          </label>
          <select
            v-model="newBgDeployment.blue_node_id"
            class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-primary focus:border-autobot-primary"
          >
            <option value="">{{ $t('deploymentsView.selectSourceNode') }}</option>
            <option v-for="opt in nodeOptions" :key="opt.value" :value="opt.value">
              {{ opt.label }}
            </option>
          </select>
        </div>

        <!-- Roles Selection -->
        <div>
          <label class="block text-sm font-medium text-autobot-text-secondary mb-2">{{ $t('deploymentsView.rolesToMigrate') }}</label>
          <BaseAlert v-if="rolesMayBeOld" variant="warning" size="compact" class="mb-2" data-testid="roles-may-be-old" :message="$t('deploymentsView.roleListMayBeOld')" />
          <div class="flex flex-wrap gap-2">
            <button
              v-for="role in availableRoles"
              :key="role"
              @click="toggleRole(role)"
              :class="[
                'px-3 py-1 text-sm font-medium rounded-full border transition-colors',
                (newBgDeployment.roles as string[]).includes(role)
                  ? 'bg-autobot-primary-bg text-autobot-primary-hover border-autobot-primary-light'
                  : 'bg-autobot-bg-secondary text-autobot-text-secondary border-autobot-border hover:bg-autobot-bg-hover'
              ]"
            >
              {{ role }}
              <span
                v-if="getRoleOwnerHostname(role)"
                class="text-xs opacity-75 ml-1"
              >({{ getRoleOwnerHostname(role) }})</span>
            </button>
          </div>
        </div>

        <!-- Green Node Selection -->
        <div>
          <label class="block text-sm font-medium text-autobot-text-secondary mb-1">
            <span class="flex items-center gap-2">
              <div class="w-3 h-3 rounded-full bg-autobot-dot-ok"></div>{{ $t('deploymentsView.greenNodeTarget') }}</span>
          </label>
          <div v-if="isLoadingEligible" class="text-sm text-autobot-text-tertiary py-2">{{ $t('deploymentsView.findingEligibleNodes') }}</div>
          <div v-else-if="eligibleNodes.length > 0">
            <select
              v-model="newBgDeployment.green_node_id"
              class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-primary focus:border-autobot-primary"
            >
              <option value="">{{ $t('deploymentsView.selectTargetNode') }}</option>
              <option
                v-for="node in eligibleNodes"
                :key="node.node_id"
                :value="node.node_id"
                :disabled="node.node_id === newBgDeployment.blue_node_id"
              >{{ $t('deploymentsView.hostnameValue1Capacity', { hostname: node.hostname, value1: node.available_capacity.toFixed(0) }) }}</option>
            </select>
          </div>
          <div v-else-if="newBgDeployment.roles.length > 0" class="text-sm text-autobot-warning py-2">{{ $t('deploymentsView.noEligibleNodesFoundForThese') }}</div>
          <div v-else>
            <select
              v-model="newBgDeployment.green_node_id"
              class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-primary focus:border-autobot-primary"
            >
              <option value="">{{ $t('deploymentsView.selectTargetNode') }}</option>
              <option
                v-for="opt in nodeOptions"
                :key="opt.value"
                :value="opt.value"
                :disabled="opt.value === newBgDeployment.blue_node_id"
              >
                {{ opt.label }}
              </option>
            </select>
          </div>
        </div>

        <!-- Deployment Type -->
        <div>
          <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('deploymentsView.deploymentType') }}</label>
          <select
            v-model="newBgDeployment.deployment_type"
            class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-primary focus:border-autobot-primary"
          >
            <option value="upgrade">{{ $t('deploymentsView.upgrade') }}</option>
            <option value="migration">{{ $t('deploymentsView.migration') }}</option>
            <option value="failover">{{ $t('deploymentsView.failover') }}</option>
          </select>
        </div>

        <!-- Options -->
        <div class="flex items-center gap-6">
          <label class="flex items-center gap-2">
            <input
              type="checkbox"
              v-model="newBgDeployment.auto_rollback"
              class="w-4 h-4 text-autobot-primary border-autobot-border-strong rounded-sm focus:ring-autobot-primary"
            />
            <span class="text-sm text-autobot-text-secondary">{{ $t('deploymentsView.autoRollbackOnFailure') }}</span>
          </label>
          <label class="flex items-center gap-2">
            <input
              type="checkbox"
              v-model="newBgDeployment.purge_on_complete"
              class="w-4 h-4 text-autobot-primary border-autobot-border-strong rounded-sm focus:ring-autobot-primary"
            />
            <span class="text-sm text-autobot-text-secondary">{{ $t('deploymentsView.purgeBlueRolesAfterCompletion') }}</span>
          </label>
        </div>

        <!-- Info Box -->
        <BaseAlert variant="info" size="compact" :message="$t('deploymentsView.theGreenNodeWillTemporarilyBorrow')" />
      </div>
      <template #actions>
        <button
          @click="showBgCreateDialog = false; resetBgForm()"
          class="px-4 py-2 text-sm font-medium text-autobot-text-secondary bg-autobot-bg-tertiary rounded-md hover:bg-autobot-bg-active"
        >{{ $t('deploymentsView.cancel') }}</button>
        <button
          @click="handleCreateBgDeployment"
          :disabled="!newBgDeployment.blue_node_id || !newBgDeployment.green_node_id || newBgDeployment.roles.length === 0 || isCreatingBg"
          class="px-4 py-2 text-sm font-medium text-autobot-text-on-primary bg-autobot-primary rounded-md hover:bg-autobot-primary-hover disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2"
        >
          <div v-if="isCreatingBg" class="animate-spin w-4 h-4 border-2 border-white border-t-transparent rounded-full"></div>{{ $t('deploymentsView.startDeployment') }}</button>
      </template>
    </BaseModal>

    <!-- Standard Deployment Details Modal -->
    <BaseModal
      v-if="selectedDeployment"
      :model-value="showDetailsModal"
      :title="$t('deploymentsView.deploymentDetails')"
      width="42rem"
      :close-label="$t('deploymentsView.close')"
      @close="closeDetails"
    >
      <template #subtitle>
        <span v-if="selectedDeployment" :class="['px-2 py-1 text-xs font-medium rounded-full', getStatusClass(selectedDeployment.status)]">
          {{ selectedDeployment.status.replaceAll('_', ' ') }}
        </span>
      </template>
      <div class="grid grid-cols-2 gap-4 mb-6">
        <div>
          <p class="text-sm text-autobot-text-tertiary">{{ $t('deploymentsView.deploymentID') }}</p>
          <p class="font-mono text-sm">{{ selectedDeployment.deployment_id }}</p>
        </div>
        <div>
          <p class="text-sm text-autobot-text-tertiary">{{ $t('deploymentsView.nodeID') }}</p>
          <p class="font-mono text-sm">{{ selectedDeployment.node_id }}</p>
        </div>
        <div>
          <p class="text-sm text-autobot-text-tertiary">{{ $t('deploymentsView.startedAt') }}</p>
          <p class="text-sm">{{ formatFleetDateTime(selectedDeployment.started_at, '-') }}</p>
        </div>
        <div>
          <p class="text-sm text-autobot-text-tertiary">{{ $t('deploymentsView.completedAt') }}</p>
          <p class="text-sm">{{ formatFleetDateTime(selectedDeployment.completed_at, '-') }}</p>
        </div>
      </div>

      <div class="mb-6">
        <p class="text-sm text-autobot-text-tertiary mb-2">{{ $t('deploymentsView.roles') }}</p>
        <div class="flex flex-wrap gap-2">
          <span
            v-for="role in selectedDeployment.roles"
            :key="role"
            class="px-3 py-1 text-sm font-medium bg-autobot-primary-bg text-autobot-primary-hover rounded-full"
          >
            {{ role }}
          </span>
        </div>
      </div>

      <div v-if="selectedDeployment.error" class="mb-6">
        <p class="text-sm text-autobot-text-tertiary mb-2">{{ $t('deploymentsView.error') }}</p>
        <BaseAlert variant="error">
          <p class="text-sm font-mono whitespace-pre-wrap">{{ selectedDeployment.error }}</p>
        </BaseAlert>
      </div>

      <div v-if="selectedDeployment.playbook_output">
        <p class="text-sm text-autobot-text-tertiary mb-2">{{ $t('deploymentsView.playbookOutput') }}</p>
        <div class="bg-autobot-bg-tertiary rounded-lg p-4 overflow-x-auto">
          <pre class="text-sm text-autobot-text-primary font-mono whitespace-pre-wrap">{{ selectedDeployment.playbook_output }}</pre>
        </div>
      </div>
      <template #actions>
        <button
          v-if="selectedDeployment.status === 'completed'"
          @click="handleRollback(selectedDeployment.deployment_id); closeDetails()"
          :disabled="isRollingBack === selectedDeployment.deployment_id"
          class="btn bg-autobot-warning text-(--text-on-warning) hover:bg-autobot-warning-hover disabled:opacity-50"
        >
          {{ isRollingBack === selectedDeployment.deployment_id ? $t('deploymentsView.rollingBack') : $t('deploymentsView.rollback') }}
        </button>
        <button
          v-if="selectedDeployment.status === 'failed'"
          @click="handleRetry(selectedDeployment.deployment_id); closeDetails()"
          :disabled="isRetrying === selectedDeployment.deployment_id"
          class="btn btn-primary disabled:opacity-50"
        >
          {{ isRetrying === selectedDeployment.deployment_id ? $t('deploymentsView.retrying') : $t('deploymentsView.retryDeployment2') }}
        </button>
        <button @click="closeDetails" class="btn btn-secondary">{{ $t('deploymentsView.close') }}</button>
      </template>
    </BaseModal>

    <!-- Blue-Green Details Modal -->
    <BaseModal
      v-if="selectedBgDeployment"
      :model-value="showBgDetailsModal"
      :title="$t('deploymentsView.blueGreenDeploymentDetails')"
      width="42rem"
      :close-label="$t('deploymentsView.close')"
      @close="closeBgDetails"
    >
      <template #subtitle>
        <span v-if="selectedBgDeployment" :class="['px-2 py-1 text-xs font-medium rounded-full', getStatusClass(selectedBgDeployment.status)]">
          {{ selectedBgDeployment.status.replaceAll('_', ' ') }}
        </span>
      </template>
      <!-- Node Info -->
      <div class="grid grid-cols-2 gap-4 mb-6">
        <div class="p-4 bg-autobot-info-bg rounded-lg">
          <p class="text-sm font-medium text-autobot-pill-info-fg mb-1">{{ $t('deploymentsView.blueNodeSource') }}</p>
          <p class="text-lg font-semibold text-autobot-pill-info-fg">{{ getNodeHostname(selectedBgDeployment.blue_node_id) }}</p>
          <p class="text-xs text-autobot-text-link mt-1">{{ $t('deploymentsView.rolesValue0', { value0: selectedBgDeployment.blue_roles.join(', ') }) }}</p>
        </div>
        <div class="p-4 bg-autobot-success-bg rounded-lg">
          <p class="text-sm font-medium text-autobot-pill-ok-fg mb-1">{{ $t('deploymentsView.greenNodeTarget') }}</p>
          <p class="text-lg font-semibold text-autobot-pill-ok-fg">{{ getNodeHostname(selectedBgDeployment.green_node_id) }}</p>
          <p class="text-xs text-autobot-success mt-1">{{ $t('deploymentsView.borrowedValue0', { value0: selectedBgDeployment.borrowed_roles.join(', ') || $t('deploymentsView.noneYet') }) }}</p>
        </div>
      </div>

      <!-- Progress -->
      <div class="mb-6">
        <div class="flex items-center justify-between mb-2">
          <p class="text-sm font-medium text-autobot-text-secondary">{{ $t('deploymentsView.progress') }}</p>
          <p class="text-sm text-autobot-text-tertiary">{{ selectedBgDeployment.progress_percent }}%</p>
        </div>
        <div class="w-full bg-autobot-bg-active rounded-full h-3">
          <div
            class="bg-autobot-primary h-3 rounded-full transition-all"
            :style="{ width: `${selectedBgDeployment.progress_percent}%` }"
          ></div>
        </div>
        <p v-if="selectedBgDeployment.current_step" class="text-sm text-autobot-text-tertiary mt-2">
          {{ selectedBgDeployment.current_step }}
        </p>
      </div>

      <!-- Error -->
      <div v-if="selectedBgDeployment.error" class="mb-6">
        <p class="text-sm text-autobot-text-tertiary mb-2">{{ $t('deploymentsView.error') }}</p>
        <BaseAlert variant="error">
          <p class="text-sm font-mono whitespace-pre-wrap">{{ selectedBgDeployment.error }}</p>
        </BaseAlert>
      </div>

      <!-- Configuration -->
      <div class="grid grid-cols-2 gap-4">
        <div>
          <p class="text-sm text-autobot-text-tertiary">{{ $t('deploymentsView.deploymentType') }}</p>
          <p class="text-sm font-medium capitalize">{{ selectedBgDeployment.deployment_type }}</p>
        </div>
        <div>
          <p class="text-sm text-autobot-text-tertiary">{{ $t('deploymentsView.autoRollback') }}</p>
          <p class="text-sm font-medium">{{ selectedBgDeployment.auto_rollback ? $t('deploymentsView.yes') : $t('deploymentsView.no') }}</p>
        </div>
        <div>
          <p class="text-sm text-autobot-text-tertiary">{{ $t('deploymentsView.purgeOnComplete') }}</p>
          <p class="text-sm font-medium">{{ selectedBgDeployment.purge_on_complete ? $t('deploymentsView.yes') : $t('deploymentsView.no') }}</p>
        </div>
        <div>
          <p class="text-sm text-autobot-text-tertiary">{{ $t('deploymentsView.started') }}</p>
          <p class="text-sm font-medium">{{ formatFleetDateTime(selectedBgDeployment.started_at, '-') }}</p>
        </div>
      </div>
      <template #actions>
        <button
          v-if="selectedBgDeployment.status === 'verifying'"
          @click="handleBgSwitch(selectedBgDeployment.bg_deployment_id); closeBgDetails()"
          class="btn bg-autobot-primary text-autobot-text-on-primary hover:bg-autobot-primary-hover"
        >{{ $t('deploymentsView.switchToGreen') }}</button>
        <button
          v-if="selectedBgDeployment.status === 'active'"
          @click="handleBgRollback(selectedBgDeployment.bg_deployment_id); closeBgDetails()"
          class="btn bg-autobot-warning text-(--text-on-warning) hover:bg-autobot-warning-hover"
        >{{ $t('deploymentsView.rollback') }}</button>
        <button
          v-if="selectedBgDeployment.status === 'failed'"
          @click="handleBgRetry(selectedBgDeployment.bg_deployment_id); closeBgDetails()"
          :disabled="isRetryingBg === selectedBgDeployment.bg_deployment_id"
          class="btn bg-autobot-primary text-autobot-text-on-primary hover:bg-autobot-primary-hover disabled:opacity-50"
        >
          {{ isRetryingBg === selectedBgDeployment.bg_deployment_id ? $t('deploymentsView.retrying') : $t('deploymentsView.retryDeployment2') }}
        </button>
        <button @click="closeBgDetails" class="btn btn-secondary">{{ $t('deploymentsView.close') }}</button>
      </template>
    </BaseModal>
  </div>
</template>
