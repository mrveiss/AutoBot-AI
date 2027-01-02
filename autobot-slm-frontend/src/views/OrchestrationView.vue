<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * Unified OrchestrationView - Complete orchestration management (Issue #850 Phase 4)
 *
 * Consolidates pages into a single tabbed view:
 * 1. Per-Node Control (from ServicesView — live WebSocket status,
 *    progress-tracked restart-all, Redis panel, category reassignment; #15224)
 *
 *    Capability diff vs the deleted ServicesView.vue, stated in full so that
 *    "full parity" is a claim someone can check rather than take on trust:
 *      - ported: expand/collapse all, status + category filters and counts,
 *        auto-refresh, Redis panel, status/category badges, per-service action
 *        buttons, category reassignment, failure reporting on every action.
 *      - DROPPED ON PURPOSE: the fleet summary card row (Nodes / Total /
 *        Running / Stopped / Failed, ServicesView.vue:510-535). The
 *        Infrastructure tab already carries an equivalent grid, and per-node
 *        counts survive on each NodeHealthCard, so restoring it here would be
 *        a third copy of the same numbers. Recorded rather than silently lost.
 *      - not a capability: ServicesView's `lastRefresh` was assigned but never
 *        rendered.
 * 2. Fleet Operations (from OrchestrationView)
 * 3. Roles & Deployment (from RolesView)
 * 4. Migration & Advanced (from OrchestrationView)
 * 5. Replication (mounts ReplicationView.vue as-is; #15225)
 * 6. Infrastructure Overview (fleet status + service summary)
 */

import { ref, reactive, computed, onMounted, onUnmounted, watch } from 'vue'
import { BaseAlert, PollingPausedAlert, createLogger, useToast, ownValue } from '@autobot/ui'
import { useRoute, useRouter } from 'vue-router'
import { readSlmToken } from '@/utils/authStorage'
import { useOrchestrationManagement } from '@/composables/useOrchestrationManagement'
import {
  useRoles,
  type Role,
  type PlaybookMigrateResult,
  type NodeRolesInfo,
  type PostSyncAction,
  joinSystemdUnits,
  parseSystemdUnits,
} from '@/composables/useRoles'
import { useSlmApi } from '@/composables/useSlmApi'
import ServiceStatusBadge from '@/components/orchestration/ServiceStatusBadge.vue'
import ServiceActionButtons from '@/components/orchestration/ServiceActionButtons.vue'
import NodeHealthCard from '@/components/orchestration/NodeHealthCard.vue'
import RestartConfirmDialog from '@/components/orchestration/RestartConfirmDialog.vue'
import PostSyncActionBadges from '@/components/orchestration/PostSyncActionBadges.vue'
import RedisServicePanel from '@/components/RedisServicePanel.vue'
import ReplicationView from '@/views/ReplicationView.vue'
import type { NodeStatus, ServiceStatus } from '@/types/slm'
// #15401: ServiceStatus now carries the agent's full run-state vocabulary;
// ServiceActionButtons takes the four values it has actions for.
import { normalizeServiceStatus } from '@/utils/node-status'
import { useI18n } from 'vue-i18n'
import { throwUnlessLoaded, useDashboardPoller } from '@/composables/useDashboardPoller'

const logger = createLogger('OrchestrationView')

// Initialize composables
const route = useRoute()
const router = useRouter()
const orchestration = useOrchestrationManagement()
const roles = useRoles()
const slmApi = useSlmApi()
const { showToast } = useToast()
const { t } = useI18n()

// Role ownership map: role_name -> node_id (#1389)
const roleOwners = ref<Record<string, string>>({})

// The Redis panel acts on the node holding the `redis` role, through that role's unit (#16245).
// #16025 made systemd_service a sequence (a role can own >1 unit); redis owns exactly one.
const redisSystemdService = computed(
  () => roles.roles.find((role) => role.name === 'redis')?.systemd_service?.[0] ?? undefined,
)

async function fetchRoleOwners(): Promise<void> {
  try {
    roleOwners.value = await slmApi.getRoleOwners()
  } catch {
    logger.warn('Failed to fetch role owners')
  }
}

function getRoleOwnerLabel(roleName: string): string {
  const ownerId = ownValue(roleOwners.value, roleName, '')
  if (!ownerId) return ''
  const node = orchestration.fleetStore.nodeList.find(
    (n) => n.node_id === ownerId,
  )
  return node ? node.hostname : ownerId
}

// =============================================================================
// Tab Management (Issue #924: subroutes via :tab? param)
// =============================================================================

// Issue #15225: 'replication' added — consolidates /replications and the
// /backups replications tab into a single orchestration tab.
const VALID_TABS = ['per-node', 'fleet', 'roles', 'migration', 'replication', 'infrastructure'] as const
type Tab = (typeof VALID_TABS)[number]

function resolveTab(param: unknown): Tab {
  const t = param as string
  return VALID_TABS.includes(t as Tab) ? (t as Tab) : 'per-node'
}

const activeTab = ref<Tab>(resolveTab(route.params.tab))

// Keep activeTab in sync when the user navigates via browser back/forward
watch(() => route.params.tab, (tab) => {
  activeTab.value = resolveTab(tab)
})

function navigateToTab(tab: Tab): void {
  activeTab.value = tab
  router.push({ name: 'orchestration', params: { tab } })
}

const tabs = computed<{ id: Tab; label: string; icon: string }[]>(() => [
  { id: 'per-node', label: t('orchestrationView.tabPerNode'), icon: 'server' },
  { id: 'fleet', label: t('orchestrationView.tabFleet'), icon: 'globe' },
  { id: 'roles', label: t('orchestrationView.tabRoles'), icon: 'cog' },
  { id: 'migration', label: t('orchestrationView.tabMigration'), icon: 'arrows' },
  { id: 'replication', label: t('orchestrationView.tabReplication'), icon: 'replicate' },
  { id: 'infrastructure', label: t('orchestrationView.tabInfrastructure'), icon: 'chart' },
])

// =============================================================================
// Tab 1: Per-Node Control State
// =============================================================================

const searchQuery = ref('')
const categoryFilter = ref<'autobot' | 'system' | 'all'>('autobot')
const statusFilter = ref<string>('all')
const expandedNodes = ref<Set<string>>(new Set())
const autoRefresh = ref(true)

// Status filter options (parity with ServicesView.vue — #15224)
const statusFilterOptions = computed(() => [
  { value: 'all', label: t('orchestrationView.allServices') },
  { value: 'running', label: t('orchestrationView.running') },
  { value: 'stopped', label: t('orchestrationView.stopped') },
  { value: 'failed', label: t('orchestrationView.failed') },
])

// Group services by node
interface NodeServiceGroup {
  nodeId: string
  hostname: string
  ipAddress: string
  status: NodeStatus
  services: Array<{
    service_name: string
    category: string
    status: ServiceStatus
    ip_address: string | null
    port: number | null
  }>
  runningCount: number
  stoppedCount: number
  failedCount: number
}

const servicesByNode = computed<NodeServiceGroup[]>(() => {
  const nodeMap = new Map<string, NodeServiceGroup>()

  // Initialize from nodes
  for (const node of orchestration.fleetStore.nodeList) {
    nodeMap.set(node.node_id, {
      nodeId: node.node_id,
      hostname: node.hostname,
      ipAddress: node.ip_address,
      status: node.status,
      services: [],
      runningCount: 0,
      stoppedCount: 0,
      failedCount: 0,
    })
  }

  // Populate with services
  if (Array.isArray(orchestration.fleetServices)) {
    for (const fleetService of orchestration.fleetServices) {
      // Apply category filter
      if (categoryFilter.value !== 'all' && fleetService.category !== categoryFilter.value) {
        continue
      }

      // Apply search filter
      if (
        searchQuery.value &&
        !fleetService.service_name.toLowerCase().includes(searchQuery.value.toLowerCase())
      ) {
        continue
      }

      for (const nodeStatus of fleetService.nodes) {
      const nodeGroup = nodeMap.get(nodeStatus.node_id)
      if (!nodeGroup) continue

      // Apply status filter
      if (statusFilter.value !== 'all' && nodeStatus.status !== statusFilter.value) {
        continue
      }

      nodeGroup.services.push({
        service_name: fleetService.service_name,
        category: fleetService.category,
        status: nodeStatus.status,
        ip_address: nodeStatus.ip_address ?? null,
        port: nodeStatus.port ?? null,
      })

      // Update counts
      if (nodeStatus.status === 'running') nodeGroup.runningCount++
      else if (nodeStatus.status === 'stopped') nodeGroup.stoppedCount++
      else if (nodeStatus.status === 'failed') nodeGroup.failedCount++
    }
  }
  }

  // Filter out nodes with no services (after filtering)
  return Array.from(nodeMap.values()).filter((node) => node.services.length > 0)
})

const categoryCounts = computed(() => {
  const counts = { autobot: 0, system: 0, all: 0 }
  if (Array.isArray(orchestration.fleetServices)) {
    for (const svc of orchestration.fleetServices) {
      counts[svc.category as 'autobot' | 'system']++
      counts.all++
    }
  }
  return counts
})

// =============================================================================
// Tab 2: Fleet Operations State
// =============================================================================

const fleetSearchQuery = ref('')
const fleetCategoryFilter = ref<'autobot' | 'system' | 'all'>('autobot')

const expandedFleetServices = ref<Set<string>>(new Set())

function toggleFleetService(serviceName: string): void {
  const next = new Set(expandedFleetServices.value)
  if (next.has(serviceName)) {
    next.delete(serviceName)
  } else {
    next.add(serviceName)
  }
  expandedFleetServices.value = next
}

function fleetServiceCount(nodeId: string): number {
  return orchestration.fleetServices.reduce((sum, svc) => sum + svc.nodes.filter((n) => n.node_id === nodeId).length, 0)
}

function getNodeHostname(nodeId: string): string {
  const node = orchestration.fleetStore.nodeList.find((n) => n.node_id === nodeId)
  return node?.hostname ?? nodeId
}

function capitalize(s: string): string {
  return s.charAt(0).toUpperCase() + s.slice(1)
}

// Per-service fleet action confirmation
const showFleetServiceConfirm = ref(false)
const pendingFleetServiceAction = ref<{
  serviceName: string
  action: 'start' | 'stop' | 'restart'
  affectedNodes: Array<{ nodeId: string; hostname: string }>
} | null>(null)

function handleFleetServiceAction(
  serviceName: string,
  action: 'start' | 'stop' | 'restart',
): void {
  const service = orchestration.fleetServices.find((s) => s.service_name === serviceName)
  const affectedNodes = (service?.nodes ?? []).map((n) => ({
    nodeId: n.node_id,
    hostname: n.hostname,
  }))
  pendingFleetServiceAction.value = { serviceName, action, affectedNodes }
  showFleetServiceConfirm.value = true
}

async function confirmFleetServiceAction(): Promise<void> {
  const pending = pendingFleetServiceAction.value
  showFleetServiceConfirm.value = false
  pendingFleetServiceAction.value = null
  if (!pending) return
  await handleFleetAction(pending.serviceName, pending.action)
}

const fleetServiceConfirmMessage = computed(() => {
  const pending = pendingFleetServiceAction.value
  if (!pending) return ''
  const nodeList = pending.affectedNodes
    .map((n) => `• ${n.hostname} <span class="text-autobot-text-tertiary">${n.nodeId}</span>`)
    .join('<br>')
  return (
    `<strong>${capitalize(pending.action)}</strong> <code>${pending.serviceName}</code>` +
    ` on ${pending.affectedNodes.length} node(s):<br><br>${nodeList}`
  )
})

const fleetServiceConfirmTitle = computed(() => {
  const pending = pendingFleetServiceAction.value
  if (!pending) return 'Confirm Action'
  return `${capitalize(pending.action)} Fleet Service`
})

const fleetServiceConfirmButtonText = computed(() => {
  const pending = pendingFleetServiceAction.value
  if (!pending) return 'Confirm'
  return capitalize(pending.action)
})

const filteredFleetServices = computed(() => {
  if (!Array.isArray(orchestration.fleetServices)) {
    return []
  }
  return orchestration.fleetServices.filter((svc) => {
    // Category filter
    if (fleetCategoryFilter.value !== 'all' && svc.category !== fleetCategoryFilter.value) {
      return false
    }
    // Search filter
    if (
      fleetSearchQuery.value &&
      !svc.service_name.toLowerCase().includes(fleetSearchQuery.value.toLowerCase())
    ) {
      return false
    }
    return true
  })
})

// =============================================================================
// Tab 3: Roles & Deployment State
// =============================================================================

const showRoleForm = ref(false)
const editingRole = ref<string | null>(null)
const roleFormData = ref({
  name: '',
  display_name: '',
  sync_type: 'component',
  source_paths: '',
  target_path: '/opt/autobot',
  systemd_service: '',
  auto_restart: false,
  health_check_port: '',
  health_check_path: '',
  pre_sync_cmd: '',
  post_sync_cmd: '',
  required: false,
  degraded_without: '',
})

// =============================================================================
// Tab 4: Role Assignment State (quick assign without full migration)
// =============================================================================

const assignNodeId = ref('')

function isRoleAssigned(nodeId: string, roleName: string): boolean {
  const cached = nodeRolesCache[nodeId]
  if (!cached) return false
  return cached.roles.some(
    (r) => r.role_name === roleName && r.status !== 'not_installed',
  )
}

// #14676: a role can be assigned, listed and still deploy nothing. Surface that
// where the assignment happens rather than leaving it to a log nobody reads.
function warnIfNothingWillDeploy(unreachable?: string[]): void {
  if (!unreachable || unreachable.length === 0) return
  showToast(t('common.roleReachesNoDeployPath', { roles: unreachable.join(', ') }), 'warning')
}

async function assignRoleToNode(nodeId: string, roleName: string): Promise<void> {
  // Warn if role is already assigned to another node (#1389)
  const currentOwner = ownValue(roleOwners.value, roleName, '')
  if (currentOwner && currentOwner !== nodeId) {
    const ownerLabel = getRoleOwnerLabel(roleName)
    const confirmed = confirm(
      `Role "${roleName}" is currently assigned to ${ownerLabel}. ` +
        'Assigning it here may cause conflicts. Continue?',
    )
    if (!confirmed) return
  }
  const result = await roles.assignRole(nodeId, roleName)
  if (!result) return
  // #14676: the assignment succeeded, but the role may reach no deploy path at
  // all -- no ansible group and no dedicated playbook. That used to look
  // exactly like a working assignment.
  warnIfNothingWillDeploy(result.unreachable_roles)
  delete nodeRolesCache[nodeId]
  await loadRolesForNode(nodeId)
  fetchRoleOwners()
}

async function removeRoleFromNode(nodeId: string, roleName: string): Promise<void> {
  const result = await roles.removeRole(nodeId, roleName)
  if (!result.success) return
  delete nodeRolesCache[nodeId]
  await loadRolesForNode(nodeId)
  fetchRoleOwners()
}

// =============================================================================
// Tab 4: Migration State (role-based)
// =============================================================================

const migrationRole = ref<Role | null>(null)
const migrationSourceNode = ref('')
const migrationTargetNode = ref('')
const migrationRemoveFromSource = ref(false)
const migrationRestart = ref(true)
const migrationInProgress = ref(false)
const migrationResult = ref<{
  success: boolean
  message: string
  details: Array<{ node_id: string; success: boolean; message: string }>
} | null>(null)

// =============================================================================
// Role data: per-node detected roles cache (Issue #1129)
// =============================================================================

// Use reactive Record so Vue tracks property additions
const nodeRolesCache = reactive<Record<string, NodeRolesInfo>>(Object.create(null)) // keyed by node id
const loadingRolesForNode = reactive<Record<string, boolean>>(Object.create(null))
const playbookMigrateResult = ref<PlaybookMigrateResult | null>(null)

watch(assignNodeId, (nodeId) => {
  if (nodeId && !nodeRolesCache[nodeId]) {
    loadRolesForNode(nodeId)
  }
})

// =============================================================================
// Post-sync action badges state (Issue #1243)
// =============================================================================

const nodeActionsCache = reactive<Record<string, PostSyncAction[]>>(Object.create(null))
const executingAction = ref<{
  nodeId: string
  roleName: string
  category: string
} | null>(null)

async function loadNodeActions(nodeId: string): Promise<void> {
  const result = await roles.fetchNodeActions(nodeId)
  if (result) {
    nodeActionsCache[nodeId] = result.actions
  }
}

async function handleExecuteAction(
  nodeId: string,
  action: PostSyncAction,
): Promise<void> {
  executingAction.value = {
    nodeId,
    roleName: action.role_name,
    category: action.category,
  }
  try {
    const result = await roles.executeNodeAction(
      nodeId,
      action.role_name,
      action.category,
    )
    if (result) {
      logger.info(
        '%s %s on %s: %s',
        action.category,
        action.role_name,
        nodeId,
        result.success ? 'success' : 'failed',
      )
      if (action.category === 'restart') {
        await orchestration.fetchFleetServices()
      }
    }
  } catch (err) {
    logger.error('Action execution failed:', err)
  } finally {
    executingAction.value = null
  }
}

// =============================================================================
// Tab 5: Infrastructure Overview State
// =============================================================================

const infrastructureStats = computed(() => {
  const nodes = orchestration.fleetStore.nodeList
  return {
    totalNodes: nodes.length,
    onlineNodes: nodes.filter((n) => n.status === 'online').length,
    offlineNodes: nodes.filter((n) => n.status === 'offline').length,
    totalServices: orchestration.totalFleetServices,
    runningServices: orchestration.totalRunning,
    stoppedServices: orchestration.totalStopped,
    failedServices: orchestration.totalFailed,
  }
})

// =============================================================================
// Actions: Per-Node Control
// =============================================================================

async function handleServiceAction(
  nodeId: string,
  serviceName: string,
  action: 'start' | 'stop' | 'restart'
): Promise<void> {
  orchestration.setActiveAction(nodeId, serviceName, action)

  try {
    let result
    if (action === 'start') {
      result = await orchestration.startService(serviceName, { node_id: nodeId })
    } else if (action === 'stop') {
      result = await orchestration.stopService(serviceName, { node_id: nodeId })
    } else {
      result = await orchestration.restartService(serviceName, { node_id: nodeId })
    }

    if (result?.success) {
      logger.info(`${action} ${serviceName} on ${nodeId}: ${result.message}`)
      await orchestration.fetchFleetServices()
    }
  } catch (error) {
    logger.error(`Failed to ${action} ${serviceName}:`, error)
  } finally {
    orchestration.clearActiveAction()
  }
}

// Per-service category reassignment (ported from ServicesView.vue — #15224
// review: the consolidation had dropped this entirely, leaving
// `orchestration.updateServiceCategory` exported but uncalled outside a test)
const categoryMenuOpen = ref<string | null>(null)
const isCategoryChanging = ref(false)

function toggleCategoryMenu(key: string): void {
  categoryMenuOpen.value = categoryMenuOpen.value === key ? null : key
}

async function handleCategoryChange(
  serviceName: string,
  newCategory: 'autobot' | 'system'
): Promise<void> {
  if (isCategoryChanging.value) return

  isCategoryChanging.value = true
  categoryMenuOpen.value = null

  try {
    const success = await orchestration.updateServiceCategory(serviceName, newCategory)
    if (success) {
      logger.info(`Service ${serviceName} category changed to ${newCategory}`)
      await orchestration.fetchFleetServices()
    }
  } catch (error) {
    logger.error(`Failed to update category for ${serviceName}:`, error)
  } finally {
    isCategoryChanging.value = false
  }
}

function handleClickOutsideCategoryMenu(event: MouseEvent): void {
  const target = event.target as HTMLElement
  if (!target.closest('.category-menu-container')) {
    categoryMenuOpen.value = null
  }
}

// Restart All Services on Node (Issue #725 parity — #15224: single
// progress-tracked call to /nodes/:id/services/restart-all, replacing the
// former client-side serial loop over handleServiceAction)
const restartAllNodeId = ref<string | null>(null)
const restartAllHostname = ref<string | null>(null)
const showRestartAllConfirm = ref(false)
const isRestartingAll = ref(false)
const restartAllProgress = ref<{ total: number; completed: number } | null>(null)

// Issue #991: Fleet bulk-action confirmation dialog state
const showBulkConfirm = ref(false)
const pendingBulkAction = ref<'start' | 'stop' | 'restart' | null>(null)

async function handleRestartAllServices(nodeId: string, hostname: string): Promise<void> {
  restartAllNodeId.value = nodeId
  restartAllHostname.value = hostname
  showRestartAllConfirm.value = true
}

async function applyRestartAllResult(
  result: Awaited<ReturnType<typeof orchestration.restartAllNodeServices>>,
  hostname: string | null
): Promise<void> {
  if (!result) return

  restartAllProgress.value = { total: result.total_services, completed: result.successful_restarts }
  // Refresh first: fetchFleetServices() resets orchestration.error itself,
  // which would otherwise wipe a partial-failure message set below before
  // the banner (OrchestrationView template, orchestration.error) ever shows
  // it — a real HTTP 200 + success:false shape ServicesView.vue surfaced
  // via errorMessage and this consolidation had silently dropped (#15224 review).
  await orchestration.fetchFleetServices()

  if (result.success) {
    logger.info(`Restarted all services on ${hostname}`)
  } else {
    const message = result.message || t('orchestrationView.restartAllPartiallyFailed', { hostname })
    logger.error(`Restart all services partially failed on ${hostname}: ${result.message}`)
    orchestration.setError(message)
    showToast(message, 'error')
  }
}

async function confirmRestartAll(): Promise<void> {
  const nodeId = restartAllNodeId.value
  const hostname = restartAllHostname.value
  if (!nodeId || isRestartingAll.value) return
  showRestartAllConfirm.value = false

  isRestartingAll.value = true
  const nodeGroup = servicesByNode.value.find((n) => n.nodeId === nodeId)
  restartAllProgress.value = { total: nodeGroup?.services.length ?? 0, completed: 0 }

  try {
    const result = await orchestration.restartAllNodeServices(nodeId, {
      category: categoryFilter.value === 'all' ? undefined : categoryFilter.value,
    })
    await applyRestartAllResult(result, hostname)
  } catch (error) {
    logger.error(`Failed to restart all services on ${hostname}:`, error)
  } finally {
    isRestartingAll.value = false
    restartAllProgress.value = null
    restartAllNodeId.value = null
    restartAllHostname.value = null
  }
}

function toggleNode(nodeId: string): void {
  const next = new Set(expandedNodes.value)
  if (next.has(nodeId)) {
    next.delete(nodeId)
  } else {
    next.add(nodeId)
    loadRolesForNode(nodeId)
    if (!nodeActionsCache[nodeId]) {
      loadNodeActions(nodeId)
    }
  }
  expandedNodes.value = next
}

async function loadRolesForNode(nodeId: string): Promise<void> {
  if (ownValue(loadingRolesForNode, nodeId, false) || ownValue(nodeRolesCache, nodeId, null)) return
  loadingRolesForNode[nodeId] = true
  try {
    const data = await roles.getNodeRoles(nodeId)
    if (data) {
      nodeRolesCache[nodeId] = data
    }
  } finally {
    delete loadingRolesForNode[nodeId]
  }
}

function expandAll(): void {
  expandedNodes.value = new Set(servicesByNode.value.map((n) => n.nodeId))
}

function collapseAll(): void {
  expandedNodes.value = new Set()
}

// =============================================================================
// Actions: Fleet Operations
// =============================================================================

async function handleFleetAction(
  serviceName: string,
  action: 'start' | 'stop' | 'restart'
): Promise<void> {
  try {
    let result
    if (action === 'start') {
      result = await orchestration.startFleetService(serviceName)
    } else if (action === 'stop') {
      result = await orchestration.stopFleetService(serviceName)
    } else {
      result = await orchestration.restartFleetService(serviceName)
    }

    if (result?.success) {
      logger.info(`Fleet ${action} ${serviceName}: ${result.message}`)
      await orchestration.fetchFleetServices()
    }
  } catch (error) {
    logger.error(`Failed to ${action} ${serviceName} fleet-wide:`, error)
  }
}

// Issue #991: Show styled confirmation dialog instead of window.confirm()
function handleBulkAction(action: 'start' | 'stop' | 'restart'): void {
  pendingBulkAction.value = action
  showBulkConfirm.value = true
}

async function confirmBulkAction(): Promise<void> {
  const action = pendingBulkAction.value
  showBulkConfirm.value = false
  pendingBulkAction.value = null
  if (!action) return

  try {
    let result
    if (action === 'start') {
      result = await orchestration.startAllServices()
    } else if (action === 'stop') {
      result = await orchestration.stopAllServices()
    } else {
      result = await orchestration.restartAllServices()
    }

    if (result) {
      logger.info(`Bulk ${action}: ${result.success_count} succeeded, ${result.failure_count} failed`)
      await orchestration.fetchFleetServices()
      await orchestration.fetchFleetStatus()
    }
  } catch (error) {
    logger.error(`Failed bulk ${action}:`, error)
  }
}

// =============================================================================
// Actions: Roles & Deployment
// =============================================================================

function openCreateRoleForm(): void {
  editingRole.value = null
  roleFormData.value = {
    name: '',
    display_name: '',
    sync_type: 'component',
    source_paths: '',
    target_path: '/opt/autobot',
    systemd_service: '',
    auto_restart: false,
    health_check_port: '',
    health_check_path: '',
    pre_sync_cmd: '',
    post_sync_cmd: '',
    required: false,
    degraded_without: '',
  }
  showRoleForm.value = true
}

function openEditRoleForm(role: Role): void {
  editingRole.value = role.name
  roleFormData.value = {
    name: role.name,
    display_name: role.display_name || '',
    sync_type: role.sync_type || 'component',
    source_paths: (role.source_paths || []).join(', '),
    target_path: role.target_path,
    systemd_service: joinSystemdUnits(role.systemd_service),
    auto_restart: role.auto_restart,
    health_check_port: role.health_check_port?.toString() || '',
    health_check_path: role.health_check_path || '',
    pre_sync_cmd: role.pre_sync_cmd || '',
    post_sync_cmd: role.post_sync_cmd || '',
    required: role.required ?? false,
    degraded_without: (role.degraded_without || []).join(', '),
  }
  showRoleForm.value = true
}

async function saveRole(): Promise<void> {
  const payload = {
    name: roleFormData.value.name,
    display_name: roleFormData.value.display_name || null,
    sync_type: roleFormData.value.sync_type,
    source_paths: roleFormData.value.source_paths
      ? roleFormData.value.source_paths.split(',').map((s) => s.trim()).filter(Boolean)
      : [],
    target_path: roleFormData.value.target_path,
    systemd_service: parseSystemdUnits(roleFormData.value.systemd_service),
    auto_restart: roleFormData.value.auto_restart,
    health_check_port: roleFormData.value.health_check_port
      ? parseInt(roleFormData.value.health_check_port)
      : null,
    health_check_path: roleFormData.value.health_check_path || null,
    pre_sync_cmd: roleFormData.value.pre_sync_cmd || null,
    post_sync_cmd: roleFormData.value.post_sync_cmd || null,
    required: roleFormData.value.required,
    degraded_without: roleFormData.value.degraded_without
      ? roleFormData.value.degraded_without.split(',').map((s) => s.trim()).filter(Boolean)
      : [],
  }

  if (editingRole.value) {
    await roles.updateRole(editingRole.value, payload)
  } else {
    await roles.createRole(payload)
  }

  showRoleForm.value = false
  await roles.fetchRoles()
}

async function deleteRole(roleName: string): Promise<void> {
  if (!confirm(`Delete role "${roleName}"? This cannot be undone.`)) return
  await roles.deleteRole(roleName)
  await roles.fetchRoles()
}

// =============================================================================
// Actions: Migration (role-based)
// =============================================================================

function selectMigrationRole(role: Role): void {
  migrationRole.value = role
  migrationSourceNode.value = ''
  migrationTargetNode.value = ''
  migrationResult.value = null
}

function resetMigration(): void {
  migrationRole.value = null
  migrationSourceNode.value = ''
  migrationTargetNode.value = ''
  migrationRemoveFromSource.value = false
  migrationRestart.value = true
  migrationInProgress.value = false
  migrationResult.value = null
}

async function executeMigration(): Promise<void> {
  if (!migrationRole.value || !migrationTargetNode.value) return

  migrationInProgress.value = true
  migrationResult.value = null
  const roleName = migrationRole.value.name

  // Assign role to target node so sync picks it up
  const assigned = await roles.assignRole(migrationTargetNode.value, roleName)
  if (!assigned) {
    migrationResult.value = {
      success: false,
      message: roles.error || 'Failed to assign role to target node',
      details: [],
    }
    migrationInProgress.value = false
    return
  }

  // Sync role code to target node
  const syncResult = await roles.syncRole(roleName, [migrationTargetNode.value], migrationRestart.value)

  // Optionally remove role from source node
  if (syncResult.success && migrationRemoveFromSource.value && migrationSourceNode.value) {
    await roles.removeRole(migrationSourceNode.value, roleName)
  }

  migrationResult.value = {
    success: syncResult.success,
    message: syncResult.message,
    details: syncResult.results || [],
  }

  if (syncResult.success) {
    logger.info(`Role migration ${roleName} → ${migrationTargetNode.value}: success`)
    await Promise.allSettled([roles.fetchRoles(), orchestration.fetchFleetServices()])
  }

  migrationInProgress.value = false
}

async function executePlaybookMigration(): Promise<void> {
  if (!migrationRole.value || !migrationTargetNode.value) return
  migrationInProgress.value = true
  playbookMigrateResult.value = null
  const result = await roles.migrateRole(migrationRole.value.name, migrationTargetNode.value)
  playbookMigrateResult.value = result
  migrationInProgress.value = false
  if (result?.success) {
    await Promise.allSettled([roles.fetchRoles(), orchestration.fetchFleetServices()])
  }
}

// =============================================================================
// Lifecycle
// =============================================================================

const REFRESH_READS = ['fleetServices', 'fleetStatus', 'serviceDefinitions', 'nodes', 'roles', 'fleetHealth']

// A loader that catches its own failure resolves null/false (or rejects); only a real result is a success
const readSucceeded = (r: PromiseSettledResult<unknown>): boolean =>
  r.status === 'fulfilled' && r.value !== null && r.value !== false

async function refresh(): Promise<boolean> {
  try {
    // allSettled so one failed read does not stop the others
    const results = await Promise.allSettled([
      orchestration.fetchFleetServices(),
      orchestration.fetchFleetStatus(),
      orchestration.fetchServiceDefinitions(),
      orchestration.fleetStore.fetchNodes(),
      roles.fetchRoles(),
      roles.fetchFleetHealth(),
    ])
    const failed = REFRESH_READS.filter((_, i) => !readSucceeded(results[i]))
    if (failed.length) logger.warn(`Failed to fetch: ${failed.join(', ')}`)
    return failed.length < results.length
  } catch (err) {
    logger.error('Unexpected error during refresh:', err)
    return false
  }
}

// #19482: shared dashboard policy; refresh() is false when every read failed. Refresh/Retry restart it
let latestRefresh: Promise<boolean> = Promise.resolve(true)
const refreshPoller = useDashboardPoller(async () => {
  throwUnlessLoaded(await (latestRefresh = refresh()))
}, 15000)
const restartRefresh = () => (autoRefresh.value ? refreshPoller.start('') : (latestRefresh = refresh()))

function toggleAutoRefresh(): void {
  autoRefresh.value = !autoRefresh.value
  if (autoRefresh.value) refreshPoller.start('')
  else refreshPoller.stop()
}

onMounted(async () => {
  logger.info('OrchestrationView mounted - checking auth')
  const token = readSlmToken()
  logger.info('Auth token present:', !!token)
  if (!token) {
    logger.error('No auth token: log in at /login first')
  }

  logger.info('Calling refresh()')
  restartRefresh()
  await latestRefresh
  fetchRoleOwners()
  logger.info('After refresh:', {
    nodes: orchestration.fleetStore.nodeList.length,
    fleetServices: orchestration.fleetServices?.length || 0,
    serviceDefinitions: orchestration.serviceDefinitions?.length || 0,
    roles: roles.roles.length,
    fleetStoreError: orchestration.fleetStore.error,
    orchestrationError: orchestration.error,
    rolesError: roles.error,
    categoryFilter: categoryFilter.value,
  })

  // Log computed data for debugging
  logger.info('Computed data:', {
    servicesByNode: servicesByNode.value.length,
    categoryCounts: categoryCounts.value,
  })

  // #15224: applyServiceStatusUpdate (wired inside initializeWebSocket) keeps
  // orchestration.fleetServices current; this callback only logs.
  orchestration.initializeWebSocket((nodeId, data) => {
    logger.debug('Service status update:', nodeId, data.service_name, data.status)
  })

  document.addEventListener('click', handleClickOutsideCategoryMenu)
})

onUnmounted(() => {
  document.removeEventListener('click', handleClickOutsideCategoryMenu)
})
</script>

<template>
  <div class="p-6">
    <PollingPausedAlert :poller="refreshPoller" :message="t('common.polling.paused')" :retry-label="t('common.polling.retry')" class="mb-6" @retry="refreshPoller.start('')" />
    <!-- Header -->
    <div class="flex items-center justify-between mb-6">
      <div>
        <h1 class="text-2xl font-bold text-autobot-text-primary">{{ $t('orchestrationView.orchestration') }}</h1>
        <p class="text-sm text-autobot-text-tertiary mt-1">
          {{ $t('orchestrationView.unifiedServiceLifecycleManagement') }}
        </p>
      </div>
      <div class="flex items-center gap-3">
        <div class="flex items-center gap-1.5 text-sm">
          <span
            :class="[
              'w-2 h-2 rounded-full',
              orchestration.connected ? 'bg-autobot-dot-ok' : 'bg-autobot-dot-idle'
            ]"
          ></span>
          <span :class="orchestration.connected ? 'text-autobot-success' : 'text-autobot-text-tertiary'">
            {{ orchestration.connected ? $t('orchestrationView.live') : $t('orchestrationView.offline') }}
          </span>
        </div>
        <label class="flex items-center gap-2 text-sm text-autobot-text-secondary cursor-pointer">
          <input
            type="checkbox"
            :checked="autoRefresh"
            @change="toggleAutoRefresh"
            class="w-4 h-4 text-autobot-primary border-autobot-border-strong rounded-sm focus:ring-autobot-primary"
          />
          {{ $t('orchestrationView.autoRefresh') }}
        </label>
        <button
          @click="restartRefresh"
          :disabled="orchestration.loading"
          class="btn btn-secondary flex items-center gap-2"
        >
          <svg
            :class="['w-4 h-4', orchestration.loading ? 'animate-spin' : '']"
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
          {{ $t('orchestrationView.refresh') }}
        </button>
      </div>
    </div>

    <!-- ERROR DISPLAY -->
    <BaseAlert
      v-if="orchestration.error"
      variant="error"
      class="mb-4"
      :title="$t('orchestrationView.errorLoadingData')"
      :message="orchestration.error"
    >
      <template #actions>
        <button
          @click="restartRefresh"
          class="text-sm underline"
        >
          {{ $t('orchestrationView.retry') }}
        </button>
      </template>
    </BaseAlert>

    <!-- LOADING STATE -->
    <div v-if="orchestration.loading && !orchestration.fleetServices?.length" class="mb-4 p-8 bg-autobot-info-bg border border-autobot-primary-light rounded-lg text-center">
      <div class="inline-block animate-spin rounded-full h-8 w-8 border-b-2 border-autobot-primary mb-3"></div>
      <p class="text-sm text-autobot-text-primary">{{ $t('orchestrationView.loadingOrchestrationData') }}</p>
      <p class="text-xs text-autobot-text-link mt-1">{{ $t('orchestrationView.fetchingServicesFromCountNodes', { count: orchestration.fleetStore.nodeList.length }) }}</p>
    </div>

    <!-- Tabs -->
    <div class="border-b border-autobot-border mb-6">
      <nav class="-mb-px flex gap-6">
        <button
          v-for="tab in tabs"
          :key="tab.id"
          @click="navigateToTab(tab.id)"
          :class="[
            'py-3 px-1 border-b-2 font-medium text-sm whitespace-nowrap',
            activeTab === tab.id
              ? 'border-autobot-primary text-autobot-primary'
              : 'border-transparent text-autobot-text-tertiary hover:text-autobot-text-secondary hover:border-autobot-border-strong'
          ]"
        >
          {{ tab.label }}
        </button>
      </nav>
    </div>

    <!-- Tab Content -->
    <div>
      <!-- Tab 1: Per-Node Control -->
      <div v-if="activeTab === 'per-node'">
        <!-- Filters -->
        <div class="card p-4 mb-4">
          <div class="flex flex-wrap items-center gap-4">
            <!-- Search -->
            <div class="flex-1 min-w-64">
              <input
                v-model="searchQuery"
                type="text"
                :placeholder="$t('orchestrationView.searchServices')"
                class="w-full px-3 py-2 border rounded-lg text-sm"
              />
            </div>

            <!-- Category Tabs -->
            <div class="flex items-center gap-2">
              <button
                @click="categoryFilter = 'autobot'"
                :class="[
                  'px-3 py-1.5 text-sm font-medium rounded-lg',
                  categoryFilter === 'autobot'
                    ? 'bg-autobot-primary-bg text-autobot-primary-hover'
                    : 'bg-autobot-bg-tertiary text-autobot-text-secondary hover:bg-autobot-bg-active'
                ]"
              >{{ $t('orchestrationView.autoBotValue0', { value0: categoryCounts.autobot }) }}</button>
              <button
                @click="categoryFilter = 'system'"
                :class="[
                  'px-3 py-1.5 text-sm font-medium rounded-lg',
                  categoryFilter === 'system'
                    ? 'bg-autobot-primary-bg text-autobot-primary-hover'
                    : 'bg-autobot-bg-tertiary text-autobot-text-secondary hover:bg-autobot-bg-active'
                ]"
              >{{ $t('orchestrationView.systemValue0', { value0: categoryCounts.system }) }}</button>
              <button
                @click="categoryFilter = 'all'"
                :class="[
                  'px-3 py-1.5 text-sm font-medium rounded-lg',
                  categoryFilter === 'all'
                    ? 'bg-autobot-primary-bg text-autobot-primary-hover'
                    : 'bg-autobot-bg-tertiary text-autobot-text-secondary hover:bg-autobot-bg-active'
                ]"
              >{{ $t('orchestrationView.allValue0', { value0: categoryCounts.all }) }}</button>
            </div>

            <!-- Status Filter (parity with ServicesView.vue — #15224) -->
            <div class="flex items-center gap-2">
              <label class="text-sm text-autobot-text-secondary">{{ $t('orchestrationView.status') }}</label>
              <select
                v-model="statusFilter"
                class="border-autobot-border-strong rounded-lg text-sm focus:ring-autobot-primary focus:border-autobot-primary"
              >
                <option v-for="option in statusFilterOptions" :key="option.value" :value="option.value">
                  {{ option.label }}
                </option>
              </select>
            </div>

            <!-- Expand/Collapse -->
            <div class="flex items-center gap-2">
              <button @click="expandAll" class="text-sm text-autobot-primary hover:text-autobot-primary-dark">
                {{ $t('orchestrationView.expandAll') }}
              </button>
              <span class="text-autobot-text-tertiary">|</span>
              <button @click="collapseAll" class="text-sm text-autobot-primary hover:text-autobot-primary-dark">
                {{ $t('orchestrationView.collapseAll') }}
              </button>
            </div>
          </div>
        </div>

        <!-- Redis Service Management (ported from ServicesView.vue — #15224) -->
        <div class="mb-4">
          <RedisServicePanel :node-id="roleOwners.redis" :service-name="redisSystemdService" />
        </div>

        <!-- Services by Node -->
        <div v-if="servicesByNode.length > 0" class="space-y-4">
          <div v-for="node in servicesByNode" :key="node.nodeId" class="card overflow-hidden">
            <NodeHealthCard
              :nodeId="node.nodeId"
              :hostname="node.hostname"
              :ipAddress="node.ipAddress"
              :status="node.status"
              :runningCount="node.runningCount"
              :stoppedCount="node.stoppedCount"
              :failedCount="node.failedCount"
              :totalServices="node.services.length"
              :isExpanded="expandedNodes.has(node.nodeId)"
              :showExpandIcon="true"
              :showRestartButton="true"
              :isRestartingAll="isRestartingAll && restartAllNodeId === node.nodeId"
              :restartProgress="restartAllNodeId === node.nodeId ? restartAllProgress : null"
              @toggle="toggleNode"
              @restartAll="handleRestartAllServices"
            />

            <!-- Services + Detected Roles -->
            <div v-if="expandedNodes.has(node.nodeId)" class="border-t border-autobot-border-subtle">
              <!-- Detected roles banner (Issue #1129) -->
              <div
                v-if="ownValue(nodeRolesCache, node.nodeId, null) || ownValue(loadingRolesForNode, node.nodeId, false)"
                class="px-4 py-2 bg-autobot-info-bg border-b border-autobot-info-light flex flex-wrap items-center gap-1.5"
              >
                <span class="text-xs font-medium text-autobot-text-primary mr-1">{{ $t('orchestrationView.roles') }}</span>
                <span
                  v-for="roleItem in nodeRolesCache[node.nodeId]?.roles"
                  :key="roleItem.role_name"
                  class="inline-flex items-center px-2 py-0.5 rounded-sm text-xs font-medium"
                  :class="{
                    'bg-autobot-pill-ok-bg text-autobot-pill-ok-fg': roleItem.status === 'active',
                    'bg-autobot-pill-idle-bg text-autobot-pill-idle-fg': roleItem.status === 'inactive',
                    'bg-autobot-pill-warn-bg text-autobot-pill-warn-fg': roleItem.status === 'not_installed',
                  }"
                  :title="roleItem.assignment_type"
                >
                  {{ roleItem.role_name }}
                </span>
                <span v-if="loadingRolesForNode[node.nodeId]" class="text-xs text-autobot-text-tertiary italic">
                  {{ $t('orchestrationView.loading') }}
                </span>
              </div>
              <!-- Post-sync action badges (Issue #1243) -->
              <PostSyncActionBadges
                v-if="nodeActionsCache[node.nodeId]?.length"
                :actions="nodeActionsCache[node.nodeId]"
                :executingAction="
                  executingAction?.nodeId === node.nodeId
                    ? { roleName: executingAction.roleName, category: executingAction.category }
                    : null
                "
                @execute="(action) => handleExecuteAction(node.nodeId, action)"
              />
              <table class="w-full">
                <thead class="bg-autobot-bg-secondary">
                  <tr class="text-xs text-autobot-text-tertiary uppercase">
                    <th class="px-4 py-2 text-left">{{ $t('orchestrationView.service') }}</th>
                    <th class="px-4 py-2 text-left w-36">{{ $t('orchestrationView.endpoint') }}</th>
                    <th class="px-4 py-2 text-left w-24">{{ $t('orchestrationView.category') }}</th>
                    <th class="px-4 py-2 text-left w-24">{{ $t('orchestrationView.status') }}</th>
                    <th class="px-4 py-2 text-right w-32">{{ $t('orchestrationView.actions') }}</th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="service in node.services"
                    :key="service.service_name"
                    class="border-t border-autobot-border-subtle hover:bg-autobot-bg-hover"
                  >
                    <td class="px-4 py-2">
                      <span class="font-medium text-autobot-text-primary">{{ service.service_name }}</span>
                    </td>
                    <td class="px-4 py-2">
                      <span
                        v-if="service.port"
                        class="text-xs font-mono text-autobot-text-tertiary"
                      >{{ service.ip_address || node.ipAddress }}:{{ service.port }}</span>
                      <span v-else class="text-xs text-autobot-text-tertiary">{{ $t('orchestrationView.mdash') }}</span>
                    </td>
                    <td class="px-4 py-2">
                      <!-- Category reassignment (ported from ServicesView.vue — #15224 review) -->
                      <div class="relative category-menu-container">
                        <button
                          @click.stop="toggleCategoryMenu(`${node.nodeId}-${service.service_name}`)"
                          :class="[
                            'inline-flex items-center px-1.5 py-0.5 text-xs font-medium rounded-sm cursor-pointer hover:opacity-80',
                            service.category === 'autobot'
                              ? 'bg-autobot-pill-info-bg text-autobot-text-primary'
                              : 'bg-autobot-pill-idle-bg text-autobot-pill-idle-fg'
                          ]"
                        >
                          {{ service.category === 'autobot' ? $t('orchestrationView.autoBot') : $t('orchestrationView.system') }}
                          <svg class="w-3 h-3 ml-0.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 9l-7 7-7-7" />
                          </svg>
                        </button>
                        <div
                          v-if="categoryMenuOpen === `${node.nodeId}-${service.service_name}`"
                          class="absolute left-0 mt-1 w-28 bg-autobot-bg-elevated rounded-lg shadow-lg border border-autobot-border z-10"
                        >
                          <button
                            @click="handleCategoryChange(service.service_name, 'autobot')"
                            :disabled="isCategoryChanging"
                            class="w-full px-3 py-1.5 text-left text-xs hover:bg-autobot-bg-hover rounded-t-lg"
                          >
                            {{ $t('orchestrationView.autoBot') }}
                          </button>
                          <button
                            @click="handleCategoryChange(service.service_name, 'system')"
                            :disabled="isCategoryChanging"
                            class="w-full px-3 py-1.5 text-left text-xs hover:bg-autobot-bg-hover rounded-b-lg border-t border-autobot-border-subtle"
                          >
                            {{ $t('orchestrationView.system') }}
                          </button>
                        </div>
                      </div>
                    </td>
                    <td class="px-4 py-2">
                      <ServiceStatusBadge :status="service.status" />
                    </td>
                    <td class="px-4 py-2">
                      <ServiceActionButtons
                        :serviceName="service.service_name"
                        :nodeId="node.nodeId"
                        :status="normalizeServiceStatus(service.status)"
                        :isActionInProgress="orchestration.actionInProgress"
                        :activeAction="orchestration.activeAction"
                        @start="(nId, svc) => handleServiceAction(nId, svc, 'start')"
                        @stop="(nId, svc) => handleServiceAction(nId, svc, 'stop')"
                        @restart="(nId, svc) => handleServiceAction(nId, svc, 'restart')"
                      />
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </div>
        <div v-else class="card p-12 text-center">
          <svg class="mx-auto h-12 w-12 text-autobot-text-tertiary mb-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z"/>
          </svg>
          <p class="text-autobot-text-tertiary mb-2 font-medium">{{ $t('orchestrationView.noServicesFound') }}</p>
          <p class="text-sm text-autobot-text-tertiary mb-4">
            {{ orchestration.fleetStore.nodeList.length === 0
              ? $t('orchestrationView.noNodesAreRegisteredInThe')
              : orchestration.fleetServices?.length === 0
              ? $t('orchestrationView.noServicesAreRunningOnAny')
              : $t('orchestrationView.tryChangingTheFilterOrSearch') }}
          </p>
          <button
            @click="restartRefresh"
            class="px-4 py-2 text-sm bg-autobot-primary-bg text-autobot-primary-hover rounded-lg hover:bg-autobot-primary-light"
          >
            {{ $t('orchestrationView.refresh') }}
          </button>
        </div>
      </div>

      <!-- Tab 2: Fleet Operations -->
      <div v-if="activeTab === 'fleet'" class="space-y-4">
        <!-- Fleet Role Health (Issue #1129) -->
        <div
          v-if="roles.fleetHealth"
          class="card p-4 flex items-start gap-4"
          :class="{
            'border-autobot-success-light bg-autobot-success-bg': roles.fleetHealth.health === 'healthy',
            'border-autobot-warning-light bg-autobot-pill-warn-bg': roles.fleetHealth.health === 'degraded',
            'border-autobot-error-light bg-autobot-error-bg': roles.fleetHealth.health === 'critical',
          }"
        >
          <div class="flex-1">
            <p
              class="font-semibold text-sm"
              :class="{
                'text-autobot-pill-ok-fg': roles.fleetHealth.health === 'healthy',
                'text-autobot-pill-warn-fg': roles.fleetHealth.health === 'degraded',
                'text-autobot-error': roles.fleetHealth.health === 'critical',
              }"
            >{{ $t('orchestrationView.roleFleetHealthValue0', { value0: roles.fleetHealth.health === 'healthy' ? $t('orchestrationView.healthy') : roles.fleetHealth.health === 'degraded' ? $t('orchestrationView.degraded') : $t('orchestrationView.critical') }) }}</p>
            <p class="text-sm text-autobot-text-secondary mt-0.5">{{ roles.fleetHealth.detail }}</p>
            <div v-if="roles.fleetHealth.required_down.length > 0" class="mt-2 flex flex-wrap gap-1">
              <span
                v-for="r in roles.fleetHealth.required_down"
                :key="r"
                class="px-2 py-0.5 text-xs bg-autobot-pill-bad-bg text-autobot-pill-bad-fg rounded-sm font-medium"
              >{{ $t('orchestrationView.value0Required', { value0: r }) }}</span>
            </div>
            <div v-if="roles.fleetHealth.optional_down.length > 0" class="mt-1 flex flex-wrap gap-1">
              <span
                v-for="r in roles.fleetHealth.optional_down"
                :key="r"
                class="px-2 py-0.5 text-xs bg-autobot-pill-warn-bg text-autobot-pill-warn-fg rounded-sm"
              >{{ r }}</span>
            </div>
          </div>
        </div>

        <!-- Fleet Filter Bar -->
        <div class="card p-4">
          <div class="flex flex-wrap items-center gap-4">
            <div class="flex-1 min-w-52">
              <input
                v-model="fleetSearchQuery"
                type="text"
                :placeholder="$t('orchestrationView.searchServices')"
                class="w-full px-3 py-2 border rounded-lg text-sm"
              />
            </div>
            <div class="flex items-center gap-2">
              <button
                @click="fleetCategoryFilter = 'autobot'"
                :class="[
                  'px-3 py-1.5 text-sm font-medium rounded-lg',
                  fleetCategoryFilter === 'autobot'
                    ? 'bg-autobot-primary-bg text-autobot-primary-hover'
                    : 'bg-autobot-bg-tertiary text-autobot-text-secondary hover:bg-autobot-bg-active'
                ]"
              >{{ $t('orchestrationView.autoBotValue0', { value0: categoryCounts.autobot }) }}</button>
              <button
                @click="fleetCategoryFilter = 'system'"
                :class="[
                  'px-3 py-1.5 text-sm font-medium rounded-lg',
                  fleetCategoryFilter === 'system'
                    ? 'bg-autobot-primary-bg text-autobot-primary-hover'
                    : 'bg-autobot-bg-tertiary text-autobot-text-secondary hover:bg-autobot-bg-active'
                ]"
              >{{ $t('orchestrationView.systemValue0', { value0: categoryCounts.system }) }}</button>
              <button
                @click="fleetCategoryFilter = 'all'"
                :class="[
                  'px-3 py-1.5 text-sm font-medium rounded-lg',
                  fleetCategoryFilter === 'all'
                    ? 'bg-autobot-primary-bg text-autobot-primary-hover'
                    : 'bg-autobot-bg-tertiary text-autobot-text-secondary hover:bg-autobot-bg-active'
                ]"
              >{{ $t('orchestrationView.allValue0', { value0: categoryCounts.all }) }}</button>
            </div>
          </div>
        </div>

        <!-- Fleet Actions -->
        <div class="card p-4">
          <h3 class="font-medium text-autobot-text-primary mb-3">{{ $t('orchestrationView.fleetWideActions') }}</h3>
          <div class="flex items-center gap-3">
            <button
              @click="handleBulkAction('start')"
              :disabled="orchestration.loading"
              class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50"
            >
              {{ $t('orchestrationView.startAllServices') }}
            </button>
            <button
              @click="handleBulkAction('stop')"
              :disabled="orchestration.loading"
              class="px-4 py-2 bg-autobot-error-solid text-(--text-on-error) rounded-lg hover:bg-(--color-error-solid-hover) disabled:opacity-50"
            >
              {{ $t('orchestrationView.stopAllServices') }}
            </button>
            <button
              @click="handleBulkAction('restart')"
              :disabled="orchestration.loading"
              class="px-4 py-2 bg-autobot-warning text-(--text-on-warning) rounded-lg hover:bg-autobot-warning-hover disabled:opacity-50"
            >
              {{ $t('orchestrationView.restartAllServices') }}
            </button>
          </div>
        </div>

        <!-- Fleet Services Table -->
        <div class="card">
          <div class="px-4 py-3 bg-autobot-bg-secondary border-b">
            <h3 class="font-medium text-autobot-text-primary">{{ $t('orchestrationView.fleetServices') }}</h3>
          </div>
          <table class="w-full">
            <thead class="bg-autobot-bg-secondary">
              <tr class="text-xs text-autobot-text-tertiary uppercase">
                <th class="px-4 py-2 text-left">{{ $t('orchestrationView.service') }}</th>
                <th class="px-4 py-2 text-left">{{ $t('orchestrationView.category') }}</th>
                <th class="px-4 py-2 text-center">{{ $t('orchestrationView.running') }}</th>
                <th class="px-4 py-2 text-center">{{ $t('orchestrationView.stopped') }}</th>
                <th class="px-4 py-2 text-center">{{ $t('orchestrationView.failed') }}</th>
                <th class="px-4 py-2 text-right">{{ $t('orchestrationView.actions') }}</th>
              </tr>
            </thead>
            <tbody>
              <template v-for="service in filteredFleetServices" :key="service.service_name">
                <!-- Summary row -->
                <tr class="border-t border-autobot-border-subtle hover:bg-autobot-bg-hover">
                  <td class="px-4 py-2">
                    <div class="flex items-center gap-2">
                      <button
                        @click="toggleFleetService(service.service_name)"
                        class="text-autobot-text-tertiary hover:text-autobot-text-secondary shrink-0"
                        :title="expandedFleetServices.has(service.service_name) ? 'Collapse' : 'Expand nodes'"
                      >
                        <svg
                          class="w-4 h-4 transition-transform"
                          :class="{ 'rotate-90': expandedFleetServices.has(service.service_name) }"
                          fill="none" stroke="currentColor" viewBox="0 0 24 24"
                        >
                          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5l7 7-7 7" />
                        </svg>
                      </button>
                      <span class="font-medium text-autobot-text-primary">{{ service.service_name }}</span>
                      <span class="text-xs text-autobot-text-tertiary">{{ $t('orchestrationView.value0Nodes', { value0: service.total_nodes }) }}</span>
                    </div>
                  </td>
                  <td class="px-4 py-2">
                    <span
                      :class="[
                        'px-1.5 py-0.5 text-xs font-medium rounded-sm',
                        service.category === 'autobot'
                          ? 'bg-autobot-pill-info-bg text-autobot-text-primary'
                          : 'bg-autobot-pill-idle-bg text-autobot-pill-idle-fg'
                      ]"
                    >
                      {{ service.category === 'autobot' ? $t('orchestrationView.autoBot') : $t('orchestrationView.system') }}
                    </span>
                  </td>
                  <td class="px-4 py-2 text-center text-autobot-success font-medium">{{ service.running_count }}</td>
                  <td class="px-4 py-2 text-center text-autobot-text-tertiary font-medium">{{ service.stopped_count }}</td>
                  <td class="px-4 py-2 text-center text-autobot-error font-medium">{{ service.failed_count }}</td>
                  <td class="px-4 py-2">
                    <div class="flex items-center justify-end gap-1">
                      <button
                        @click="handleFleetServiceAction(service.service_name, 'start')"
                        class="px-2 py-1 text-xs bg-autobot-pill-ok-bg text-autobot-pill-ok-fg rounded-sm hover:bg-(--ok-bg-hover)"
                        :title="$t('orchestrationView.startOnAllNodes')"
                      >{{ $t('orchestrationView.start') }}</button>
                      <button
                        @click="handleFleetServiceAction(service.service_name, 'stop')"
                        class="px-2 py-1 text-xs bg-autobot-pill-bad-bg text-autobot-pill-bad-fg rounded-sm hover:bg-(--bad-bg-hover)"
                        :title="$t('orchestrationView.stopOnAllNodes')"
                      >{{ $t('orchestrationView.stop') }}</button>
                      <button
                        @click="handleFleetServiceAction(service.service_name, 'restart')"
                        class="px-2 py-1 text-xs bg-autobot-pill-info-bg text-autobot-text-primary rounded-sm hover:bg-autobot-info-bg"
                        :title="$t('orchestrationView.restartOnAllNodes')"
                      >{{ $t('orchestrationView.restart') }}</button>
                    </div>
                  </td>
                </tr>

                <!-- Expanded per-node rows -->
                <tr v-if="expandedFleetServices.has(service.service_name)" class="bg-autobot-bg-secondary">
                  <td colspan="6" class="px-0 py-0">
                    <table class="w-full">
                      <tbody>
                        <tr
                          v-for="nodeStatus in service.nodes"
                          :key="nodeStatus.node_id"
                          class="border-t border-autobot-border-subtle"
                        >
                          <td class="pl-12 pr-4 py-1.5 w-64">
                            <span class="text-sm text-autobot-text-secondary font-medium">
                              {{ getNodeHostname(nodeStatus.node_id) }}
                            </span>
                            <span class="text-xs text-autobot-text-tertiary ml-1.5 font-mono">{{ nodeStatus.node_id }}</span>
                          </td>
                          <td class="px-4 py-1.5 w-28">
                            <ServiceStatusBadge :status="nodeStatus.status" />
                          </td>
                          <td class="px-4 py-1.5 text-right">
                            <ServiceActionButtons
                              :serviceName="service.service_name"
                              :nodeId="nodeStatus.node_id"
                              :status="nodeStatus.status"
                              :isActionInProgress="orchestration.actionInProgress"
                              :activeAction="orchestration.activeAction"
                              @start="(nId, svc) => handleServiceAction(nId, svc, 'start')"
                              @stop="(nId, svc) => handleServiceAction(nId, svc, 'stop')"
                              @restart="(nId, svc) => handleServiceAction(nId, svc, 'restart')"
                            />
                          </td>
                        </tr>
                      </tbody>
                    </table>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>
      </div>

      <!-- Tab 3: Roles & Deployment -->
      <div v-if="activeTab === 'roles'">
        <!-- Fleet Health Banner (Issue #1129) -->
        <div
          v-if="roles.fleetHealth"
          class="card p-3 mb-4 flex items-center gap-3"
          :class="{
            'border-autobot-success-light bg-autobot-success-bg': roles.fleetHealth.health === 'healthy',
            'border-autobot-warning-light bg-autobot-pill-warn-bg': roles.fleetHealth.health === 'degraded',
            'border-autobot-error-light bg-autobot-error-bg': roles.fleetHealth.health === 'critical',
          }"
        >
          <span
            class="text-sm font-semibold"
            :class="{
              'text-autobot-pill-ok-fg': roles.fleetHealth.health === 'healthy',
              'text-autobot-pill-warn-fg': roles.fleetHealth.health === 'degraded',
              'text-autobot-error': roles.fleetHealth.health === 'critical',
            }"
          >
            {{ roles.fleetHealth.health === 'healthy' ? $t('orchestrationView.healthy') : roles.fleetHealth.health === 'degraded' ? $t('orchestrationView.degraded') : $t('orchestrationView.critical') }}
          </span>
          <span class="text-sm text-autobot-text-secondary">{{ roles.fleetHealth.detail }}</span>
        </div>

        <div class="mb-4">
          <button
            @click="openCreateRoleForm"
            class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover"
          >{{ $t('orchestrationView.createRole') }}</button>
        </div>

        <!-- Role Form -->
        <div v-if="showRoleForm" class="card mb-6">
          <div class="px-4 py-3 bg-autobot-bg-secondary border-b flex items-center justify-between">
            <h3 class="font-medium text-autobot-text-primary">
              {{ editingRole ? $t('orchestrationView.editRole', { name: editingRole }) : $t('orchestrationView.createRole') }}
            </h3>
            <button @click="showRoleForm = false" class="text-autobot-text-tertiary hover:text-autobot-text-secondary">
              &times;
            </button>
          </div>
          <form @submit.prevent="saveRole" class="p-4 space-y-4">
            <div class="grid grid-cols-2 gap-4">
              <div>
                <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('orchestrationView.name') }}</label>
                <input
                  v-model="roleFormData.name"
                  :disabled="!!editingRole"
                  required
                  class="w-full px-3 py-2 border rounded-lg text-sm disabled:bg-autobot-bg-tertiary"
                  :placeholder="$t('orchestrationView.eGRedisServer')"
                />
              </div>
              <div>
                <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('orchestrationView.displayName') }}</label>
                <input
                  v-model="roleFormData.display_name"
                  class="w-full px-3 py-2 border rounded-lg text-sm"
                  :placeholder="$t('orchestrationView.eGRedisServer2')"
                />
              </div>
              <div>
                <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('orchestrationView.syncType') }}</label>
                <select v-model="roleFormData.sync_type" class="w-full px-3 py-2 border rounded-lg text-sm">
                  <option value="component">{{ $t('orchestrationView.component') }}</option>
                  <option value="full">{{ $t('orchestrationView.full') }}</option>
                  <option value="config">{{ $t('orchestrationView.configOnly') }}</option>
                </select>
              </div>
              <div>
                <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('orchestrationView.targetPath') }}</label>
                <input
                  v-model="roleFormData.target_path"
                  required
                  class="w-full px-3 py-2 border rounded-lg text-sm"
                  :placeholder="$t('orchestrationView.optAutobot')"
                />
              </div>
              <div class="col-span-2">
                <label class="block text-sm font-medium text-autobot-text-secondary mb-1"
                  >{{ $t('orchestrationView.sourcePathsCommaSeparated') }}</label
                >
                <input
                  v-model="roleFormData.source_paths"
                  class="w-full px-3 py-2 border rounded-lg text-sm"
                  :placeholder="$t('orchestrationView.autobotSlmBackendAutobotShared')"
                />
              </div>
              <div>
                <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('orchestrationView.systemdService') }}</label>
                <input
                  v-model="roleFormData.systemd_service"
                  class="w-full px-3 py-2 border rounded-lg text-sm"
                  :placeholder="$t('orchestrationView.egAutobotSlmService')"
                />
              </div>
              <div class="flex items-center gap-2 pt-6">
                <input
                  id="auto-restart"
                  type="checkbox"
                  v-model="roleFormData.auto_restart"
                  class="rounded-sm"
                />
                <label for="auto-restart" class="text-sm text-autobot-text-secondary"
                  >{{ $t('orchestrationView.autoRestartOnDeploy') }}</label
                >
              </div>
              <div class="flex items-center gap-2 pt-6">
                <input
                  id="required-role"
                  type="checkbox"
                  v-model="roleFormData.required"
                  class="rounded-sm"
                />
                <label for="required-role" class="text-sm text-autobot-text-secondary"
                  >{{ $t('orchestrationView.requiredCriticalIfOffline') }}</label
                >
              </div>
              <div class="col-span-2">
                <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('orchestrationView.degradedWithoutCommaSeparatedDescriptions') }}</label>
                <input
                  v-model="roleFormData.degraded_without"
                  class="w-full px-3 py-2 border rounded-lg text-sm"
                  :placeholder="$t('orchestrationView.gPUInferenceOffloadingBackendFallsBack')"
                />
              </div>
            </div>
            <div class="flex gap-2">
              <button type="submit" class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover text-sm">
                {{ editingRole ? $t('orchestrationView.update') : $t('orchestrationView.create') }}
              </button>
              <button
                type="button"
                @click="showRoleForm = false"
                class="px-4 py-2 border border-autobot-border-strong rounded-lg hover:bg-autobot-bg-hover text-sm"
              >{{ $t('orchestrationView.cancel') }}</button>
            </div>
          </form>
        </div>

        <!-- Roles Table -->
        <div class="card">
          <div class="px-4 py-3 bg-autobot-bg-secondary border-b">
            <h3 class="font-medium text-autobot-text-primary">{{ $t('orchestrationView.registeredRolesCount', { count: roles.roles.length }) }}</h3>
          </div>
          <table class="w-full">
            <thead class="bg-autobot-bg-secondary">
              <tr class="text-xs text-autobot-text-tertiary uppercase">
                <th class="px-4 py-2 text-left">{{ $t('orchestrationView.name2') }}</th>
                <th class="px-4 py-2 text-left w-20">{{ $t('orchestrationView.priority') }}</th>
                <th class="px-4 py-2 text-left">{{ $t('orchestrationView.syncType') }}</th>
                <th class="px-4 py-2 text-left">{{ $t('orchestrationView.target') }}</th>
                <th class="px-4 py-2 text-left">{{ $t('orchestrationView.service') }}</th>
                <th class="px-4 py-2 text-right">{{ $t('orchestrationView.actions') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="role in roles.roles"
                :key="role.name"
                class="border-t border-autobot-border-subtle hover:bg-autobot-bg-hover"
              >
                <td class="px-4 py-2">
                  <p class="text-sm font-medium text-autobot-text-primary">{{ role.display_name || role.name }}</p>
                  <p v-if="role.display_name" class="text-xs text-autobot-text-tertiary">{{ role.name }}</p>
                  <p
                    v-if="role.degraded_without && role.degraded_without.length > 0"
                    class="text-xs text-autobot-warning mt-0.5 truncate max-w-xs"
                    :title="role.degraded_without.join('; ')"
                  >
                    ⚠ {{ role.degraded_without[0] }}
                  </p>
                </td>
                <td class="px-4 py-2">
                  <span
                    class="px-1.5 py-0.5 text-xs font-medium rounded-sm"
                    :class="role.required ? 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg' : 'bg-autobot-pill-idle-bg text-autobot-pill-idle-fg'"
                  >
                    {{ role.required ? $t('orchestrationView.required') : $t('orchestrationView.optional') }}
                  </span>
                </td>
                <td class="px-4 py-2">
                  <span class="px-2 py-1 text-xs rounded-full bg-autobot-pill-info-bg text-autobot-text-primary">
                    {{ role.sync_type || $t('orchestrationView.component2') }}
                  </span>
                </td>
                <td class="px-4 py-2 text-sm text-autobot-text-secondary font-mono">{{ role.target_path }}</td>
                <td class="px-4 py-2 text-sm text-autobot-text-secondary">{{ joinSystemdUnits(role.systemd_service) || '-' }}</td>
                <td class="px-4 py-2 text-right">
                  <button
                    @click="openEditRoleForm(role)"
                    class="px-2 py-1 text-xs bg-autobot-bg-tertiary text-autobot-text-secondary rounded-sm hover:bg-autobot-bg-active mr-1"
                  >{{ $t('orchestrationView.edit') }}</button>
                  <button
                    @click="deleteRole(role.name)"
                    class="px-2 py-1 text-xs bg-autobot-pill-bad-bg text-autobot-pill-bad-fg rounded-sm hover:bg-(--bad-bg-hover)"
                  >{{ $t('orchestrationView.delete') }}</button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- Tab 4: Migration (role-based) -->
      <div v-if="activeTab === 'migration'" class="space-y-4">
        <!-- Quick Role Assignment Card -->
        <div class="card p-4">
          <h3 class="font-medium text-autobot-text-primary mb-1">{{ $t('orchestrationView.quickRoleAssignment') }}</h3>
          <p class="text-sm text-autobot-text-secondary mb-4">{{ $t('orchestrationView.assignOrRemoveRolesFromNodes') }}</p>

          <!-- Node selector -->
          <div class="mb-4">
            <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('orchestrationView.node') }}</label>
            <select v-model="assignNodeId" class="w-full px-3 py-2 border rounded-lg text-sm">
              <option value="">{{ $t('orchestrationView.selectANode') }}</option>
              <option
                v-for="node in orchestration.fleetStore.nodeList"
                :key="node.node_id"
                :value="node.node_id"
              >
                {{ node.hostname }} ({{ node.ip_address }})
              </option>
            </select>
          </div>

          <!-- Role matrix -->
          <div v-if="assignNodeId">
            <div v-if="loadingRolesForNode[assignNodeId]" class="text-sm text-autobot-text-tertiary italic py-2">{{ $t('orchestrationView.loadingRoles') }}</div>
            <div v-else-if="roles.roles.length === 0" class="text-sm text-autobot-text-tertiary py-2">{{ $t('orchestrationView.noRolesDefinedCreateRolesIn') }}</div>
            <div v-else class="grid grid-cols-2 gap-2">
              <div
                v-for="role in roles.roles"
                :key="role.name"
                class="flex items-center justify-between border rounded-lg p-2.5 hover:bg-autobot-bg-hover"
              >
                <div class="min-w-0 mr-2">
                  <p class="text-sm font-medium text-autobot-text-primary truncate">
                    {{ role.display_name || role.name }}
                  </p>
                  <p class="text-xs text-autobot-text-tertiary truncate">{{ joinSystemdUnits(role.systemd_service) || role.name }}</p>
                  <p
                    v-if="getRoleOwnerLabel(role.name) && roleOwners[role.name] !== assignNodeId"
                    class="text-xs text-autobot-warning truncate"
                    :title="'Currently assigned to ' + getRoleOwnerLabel(role.name)"
                  >
                    on {{ getRoleOwnerLabel(role.name) }}
                  </p>
                </div>
                <div class="shrink-0">
                  <button
                    v-if="!isRoleAssigned(assignNodeId, role.name)"
                    @click="assignRoleToNode(assignNodeId, role.name)"
                    class="px-2 py-1 text-xs bg-autobot-pill-info-bg text-autobot-text-primary rounded-sm hover:bg-autobot-info-bg whitespace-nowrap"
                  >{{ $t('orchestrationView.assign') }}</button>
                  <button
                    v-else
                    @click="removeRoleFromNode(assignNodeId, role.name)"
                    class="px-2 py-1 text-xs bg-autobot-pill-bad-bg text-autobot-pill-bad-fg rounded-sm hover:bg-(--bad-bg-hover) whitespace-nowrap"
                  >{{ $t('orchestrationView.remove') }}</button>
                </div>
              </div>
            </div>
          </div>
          <p v-else class="text-sm text-autobot-text-tertiary italic">{{ $t('orchestrationView.selectANodeAboveToManage') }}</p>
        </div>

        <!-- Step 1: Select a role -->
        <div v-if="!migrationRole" class="card p-4">
          <h3 class="font-medium text-autobot-text-primary mb-1">{{ $t('orchestrationView.roleMigration') }}</h3>
          <p class="text-sm text-autobot-text-secondary mb-4">{{ $t('orchestrationView.selectAnAutoBotRoleToMigrate') }}</p>
          <div v-if="roles.roles.length === 0" class="text-sm text-autobot-text-tertiary py-4 text-center">{{ $t('orchestrationView.noRolesDefinedCreateRolesIn') }}</div>
          <div v-else class="grid grid-cols-2 gap-3">
            <button
              v-for="role in roles.roles"
              :key="role.name"
              @click="selectMigrationRole(role)"
              class="text-left border rounded-lg p-3 hover:border-autobot-primary hover:bg-autobot-info-bg transition-colors"
            >
              <div class="flex items-center gap-2">
                <span class="font-medium text-autobot-text-primary text-sm">{{ role.display_name || role.name }}</span>
                <span
                  class="px-1.5 py-0.5 text-xs rounded-sm font-medium"
                  :class="role.required ? 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg' : 'bg-autobot-pill-idle-bg text-autobot-pill-idle-fg'"
                >
                  {{ role.required ? $t('orchestrationView.required') : $t('orchestrationView.optional') }}
                </span>
              </div>
              <div class="text-xs text-autobot-text-tertiary mt-1 truncate">
                {{ joinSystemdUnits(role.systemd_service) || $t('orchestrationView.noSystemdService') }}
              </div>
              <div class="flex items-center gap-2 mt-1">
                <span class="text-xs bg-autobot-pill-idle-bg text-autobot-pill-idle-fg rounded-sm px-1.5 py-0.5">
                  {{ role.sync_type || $t('orchestrationView.full2') }}
                </span>
                <span class="text-xs text-autobot-text-tertiary">{{ $t('orchestrationView.countSourcePathS', { count: role.source_paths.length }) }}</span>
              </div>
              <div
                v-if="role.degraded_without && role.degraded_without.length > 0"
                class="mt-1 text-xs text-autobot-warning truncate"
                :title="role.degraded_without.join('; ')"
              >
                ⚠ {{ role.degraded_without[0] }}
              </div>
            </button>
          </div>
        </div>

        <!-- Step 2: Configure migration -->
        <div v-if="migrationRole" class="card p-4">
          <div class="flex items-center justify-between mb-4">
            <h3 class="font-medium text-autobot-text-primary">{{ $t('orchestrationView.migrateName', { name: migrationRole.display_name || migrationRole.name }) }}</h3>
            <button
              @click="resetMigration()"
              class="text-sm text-autobot-text-tertiary hover:text-autobot-text-secondary underline"
            >{{ $t('orchestrationView.changeRole') }}</button>
          </div>

          <!-- Role summary -->
          <div class="bg-autobot-bg-secondary rounded-lg p-3 mb-4 text-sm grid grid-cols-2 gap-y-1">
            <div>
              <span class="text-autobot-text-tertiary">{{ $t('orchestrationView.service2') }}</span>
              {{ joinSystemdUnits(migrationRole.systemd_service) || $t('orchestrationView.none') }}
            </div>
            <div>
              <span class="text-autobot-text-tertiary">{{ $t('orchestrationView.syncType2') }}</span>
              {{ migrationRole.sync_type || $t('orchestrationView.full2') }}
            </div>
            <div>
              <span class="text-autobot-text-tertiary">{{ $t('orchestrationView.targetPath2') }}</span>
              {{ migrationRole.target_path }}
            </div>
            <div>
              <span class="text-autobot-text-tertiary">{{ $t('orchestrationView.sources') }}</span>{{ $t('orchestrationView.countPathS', { count: migrationRole.source_paths.length }) }}</div>
          </div>

          <!-- Node selection -->
          <div class="space-y-3">
            <div>
              <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('orchestrationView.sourceNode') }}<span class="text-autobot-text-tertiary font-normal">{{ $t('orchestrationView.optionalWhereRoleCurrentlyRuns') }}</span>
              </label>
              <select
                v-model="migrationSourceNode"
                class="w-full px-3 py-2 border rounded-lg text-sm"
              >
                <option value="">{{ $t('orchestrationView.notCurrentlyAssignedSkip') }}</option>
                <option
                  v-for="node in orchestration.fleetStore.nodeList"
                  :key="node.node_id"
                  :value="node.node_id"
                >
                  {{ node.hostname }} ({{ node.ip_address }})
                </option>
              </select>
            </div>
            <div>
              <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('orchestrationView.targetNode') }}<span class="text-autobot-error">*</span>
              </label>
              <select
                v-model="migrationTargetNode"
                class="w-full px-3 py-2 border rounded-lg text-sm"
              >
                <option value="">{{ $t('orchestrationView.selectTargetNode') }}</option>
                <option
                  v-for="node in orchestration.fleetStore.nodeList"
                  :key="node.node_id"
                  :value="node.node_id"
                  :disabled="node.node_id === migrationSourceNode"
                >
                  {{ node.hostname }} ({{ node.ip_address }})
                </option>
              </select>
            </div>

            <!-- Options -->
            <div class="flex flex-col gap-2 pt-1">
              <label class="flex items-center gap-2 text-sm cursor-pointer">
                <input type="checkbox" v-model="migrationRestart" class="rounded-sm" />
                <span>{{ $t('orchestrationView.restartServicesOnTargetNodeAfter') }}</span>
              </label>
              <label
                class="flex items-center gap-2 text-sm cursor-pointer"
                :class="!migrationSourceNode ? 'opacity-40' : ''"
              >
                <input
                  type="checkbox"
                  v-model="migrationRemoveFromSource"
                  :disabled="!migrationSourceNode"
                  class="rounded-sm"
                />
                <span>{{ $t('orchestrationView.removeRoleAssignmentFromSourceNode') }}</span>
              </label>
            </div>

            <!-- Actions: Code Sync -->
            <div class="flex gap-2 pt-2">
              <button
                @click="executeMigration"
                :disabled="!migrationTargetNode || migrationInProgress"
                class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50 disabled:cursor-not-allowed"
                :title="$t('orchestrationView.syncRoleCodeViaGitArchive')"
              >
                {{ migrationInProgress ? $t('orchestrationView.migrating') : $t('orchestrationView.syncDeploy') }}
              </button>
              <button
                v-if="migrationRole && migrationRole.ansible_playbook"
                @click="executePlaybookMigration"
                :disabled="!migrationTargetNode || migrationInProgress"
                class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50 disabled:cursor-not-allowed"
                :title="$t('orchestrationView.runAnsiblePlaybookForFullRole')"
              >{{ $t('orchestrationView.runAnsiblePlaybook') }}</button>
              <button
                @click="resetMigration()"
                :disabled="migrationInProgress"
                class="px-4 py-2 border border-autobot-border-strong rounded-lg hover:bg-autobot-bg-hover disabled:opacity-50"
              >{{ $t('orchestrationView.cancel') }}</button>
            </div>

            <!-- Ansible playbook info -->
            <div
              v-if="migrationRole && migrationRole.ansible_playbook"
              class="mt-2 text-xs text-autobot-text-tertiary"
            >{{ $t('orchestrationView.ansible') }}<span class="font-mono">{{ migrationRole.ansible_playbook }}</span>
            </div>
          </div>
        </div>

        <!-- Playbook Migration Result -->
        <div
          v-if="playbookMigrateResult"
          class="card p-4"
          :class="playbookMigrateResult.success ? 'border-autobot-success-light bg-autobot-success-bg' : 'border-autobot-error-light bg-autobot-error-bg'"
        >
          <p
            class="font-medium text-sm mb-2"
            :class="playbookMigrateResult.success ? 'text-autobot-pill-ok-fg' : 'text-autobot-error'"
          >{{ $t('orchestrationView.value0AnsibleMigrationOf', { value0: playbookMigrateResult.success ? '✓' : '✗' }) }}<strong>{{ playbookMigrateResult.role }}</strong>{{ $t('orchestrationView.to') }}<strong>{{ playbookMigrateResult.target_node_id }}</strong>{{ $t('orchestrationView.exitValue0', { value0: playbookMigrateResult.returncode }) }}</p>
          <pre
            v-if="playbookMigrateResult.output"
            class="text-xs bg-autobot-bg-tertiary text-autobot-text-primary rounded-sm p-3 overflow-auto max-h-48 whitespace-pre-wrap"
          >{{ playbookMigrateResult.output }}</pre>
        </div>

        <!-- Result -->
        <div
          v-if="migrationResult"
          class="card p-4"
          :class="migrationResult.success ? 'border-autobot-success-light bg-autobot-success-bg' : 'border-autobot-error-light bg-autobot-error-bg'"
        >
          <div
            class="flex items-center gap-2 font-medium mb-2"
            :class="migrationResult.success ? 'text-autobot-pill-ok-fg' : 'text-autobot-error'"
          >
            <span>{{ migrationResult.success ? '✓' : '✗' }}</span>
            <span>{{ migrationResult.message }}</span>
          </div>
          <div v-if="migrationResult.details.length > 0" class="text-sm space-y-1 mt-2">
            <div
              v-for="detail in migrationResult.details"
              :key="detail.node_id"
              :class="detail.success ? 'text-autobot-success' : 'text-autobot-error'"
            >
              {{ detail.node_id }}: {{ detail.message }}
            </div>
          </div>
          <button
            v-if="migrationResult.success"
            @click="resetMigration()"
            class="mt-3 text-sm text-autobot-text-link hover:underline"
          >{{ $t('orchestrationView.migrateAnotherRole') }}</button>
        </div>
      </div>

      <!-- Tab: Replication (Issue #15225 — consolidated from the standalone
           /replications route and the /backups replications tab). -m-6
           cancels ReplicationView.vue's own p-6 root so it isn't double
           padded inside this view's p-6 container. -->
      <div v-if="activeTab === 'replication'" class="-m-6">
        <ReplicationView />
      </div>

      <!-- Tab 5: Infrastructure Overview -->
      <div v-if="activeTab === 'infrastructure'" class="space-y-4">
        <!-- Fleet Role Health Card (Issue #1129) -->
        <div v-if="roles.fleetHealth" class="grid grid-cols-3 gap-4">
          <div
            class="card p-4 col-span-1"
            :class="{
              'border-autobot-success-light': roles.fleetHealth.health === 'healthy',
              'border-autobot-warning-light': roles.fleetHealth.health === 'degraded',
              'border-autobot-error-light': roles.fleetHealth.health === 'critical',
            }"
          >
            <p class="text-sm text-autobot-text-tertiary">{{ $t('orchestrationView.roleFleetHealth') }}</p>
            <p
              class="text-lg font-bold mt-1 capitalize"
              :class="{
                'text-autobot-success': roles.fleetHealth.health === 'healthy',
                'text-autobot-warning': roles.fleetHealth.health === 'degraded',
                'text-autobot-error': roles.fleetHealth.health === 'critical',
              }"
            >
              {{ roles.fleetHealth.health }}
            </p>
            <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('orchestrationView.countCount2RolesActive', { count: roles.roles.length - roles.fleetHealth.required_down.length - roles.fleetHealth.optional_down.length, count2: roles.roles.length }) }}</p>
          </div>
          <div class="card p-4 col-span-1">
            <p class="text-sm text-autobot-text-tertiary">{{ $t('orchestrationView.requiredRolesDown') }}</p>
            <p class="text-2xl font-bold text-autobot-error mt-1">{{ roles.fleetHealth.required_down.length }}</p>
          </div>
          <div class="card p-4 col-span-1">
            <p class="text-sm text-autobot-text-tertiary">{{ $t('orchestrationView.optionalRolesDown') }}</p>
            <p class="text-2xl font-bold text-autobot-warning mt-1">{{ roles.fleetHealth.optional_down.length }}</p>
          </div>
        </div>

        <!-- Stats Grid -->
        <div class="grid grid-cols-4 gap-4">
          <div class="card p-4">
            <p class="text-sm text-autobot-text-tertiary">{{ $t('orchestrationView.totalNodes') }}</p>
            <p class="text-2xl font-bold text-autobot-text-primary mt-1">{{ infrastructureStats.totalNodes }}</p>
            <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('orchestrationView.value0OnlineValue1Offline', { value0: infrastructureStats.onlineNodes, value1: infrastructureStats.offlineNodes }) }}</p>
          </div>
          <div class="card p-4">
            <p class="text-sm text-autobot-text-tertiary">{{ $t('orchestrationView.totalServices') }}</p>
            <p class="text-2xl font-bold text-autobot-text-primary mt-1">{{ infrastructureStats.totalServices }}</p>
          </div>
          <div class="card p-4">
            <p class="text-sm text-autobot-text-tertiary">{{ $t('orchestrationView.running') }}</p>
            <p class="text-2xl font-bold text-autobot-success mt-1">{{ infrastructureStats.runningServices }}</p>
          </div>
          <div class="card p-4">
            <p class="text-sm text-autobot-text-tertiary">{{ $t('orchestrationView.stoppedFailed') }}</p>
            <p class="text-2xl font-bold text-autobot-error mt-1">
              {{ infrastructureStats.stoppedServices + infrastructureStats.failedServices }}
            </p>
          </div>
        </div>

        <!-- Nodes List -->
        <div class="card">
          <div class="px-4 py-3 bg-autobot-bg-secondary border-b">
            <h3 class="font-medium text-autobot-text-primary">{{ $t('orchestrationView.fleetNodes') }}</h3>
          </div>
          <table class="w-full">
            <thead class="bg-autobot-bg-secondary">
              <tr class="text-xs text-autobot-text-tertiary uppercase">
                <th class="px-4 py-2 text-left">{{ $t('orchestrationView.node') }}</th>
                <th class="px-4 py-2 text-left">{{ $t('orchestrationView.iPAddress') }}</th>
                <th class="px-4 py-2 text-left">{{ $t('orchestrationView.status') }}</th>
                <th class="px-4 py-2 text-left">{{ $t('orchestrationView.services') }}</th>
                <th class="px-4 py-2 text-left">{{ $t('orchestrationView.roles2') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="node in orchestration.fleetStore.nodeList"
                :key="node.node_id"
                class="border-t border-autobot-border-subtle hover:bg-autobot-bg-hover"
              >
                <td class="px-4 py-2">
                  <span class="font-medium text-autobot-text-primary">{{ node.hostname }}</span>
                </td>
                <td class="px-4 py-2 text-sm text-autobot-text-secondary font-mono">{{ node.ip_address }}</td>
                <td class="px-4 py-2">
                  <ServiceStatusBadge :status="node.status" />
                </td>
                <td class="px-4 py-2 text-sm text-autobot-text-secondary">
                  {{ t('orchestrationView.serviceCount', { count: fleetServiceCount(node.node_id) }, fleetServiceCount(node.node_id)) }}
                </td>
                <td class="px-4 py-2">
                  <div class="flex flex-wrap gap-1">
                    <span
                      v-for="role in (node.roles as string[])"
                      :key="role"
                      class="px-1.5 py-0.5 text-xs bg-autobot-pill-info-bg text-autobot-text-primary rounded-sm"
                    >{{ role }}</span>
                    <span v-if="!node.roles || node.roles.length === 0" class="text-xs text-autobot-text-tertiary">—</span>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <!-- Restart All Confirmation Dialog (per-node) -->
    <RestartConfirmDialog
      :show="showRestartAllConfirm"
      :title="$t('orchestrationView.restartAllServices')"
      :message="$t('orchestrationView.restartAllConfirmMessage', { hostname: restartAllHostname })"
      :confirmButtonText="$t('orchestrationView.restartAllServices')"
      @confirm="confirmRestartAll"
      @cancel="showRestartAllConfirm = false"
    />

    <!-- Issue #991: Fleet Bulk Action Confirmation Dialog -->
    <RestartConfirmDialog
      :show="showBulkConfirm"
      :title="$t('orchestrationView.allFleetServicesTitle', { action: pendingBulkAction ? pendingBulkAction.charAt(0).toUpperCase() + pendingBulkAction.slice(1) : '' })"
      :message="$t('orchestrationView.bulkActionConfirmMessage', { action: pendingBulkAction, count: orchestration.fleetStore.nodeList.length })"
      :confirmButtonText="$t('orchestrationView.allFleetServicesButton', { action: pendingBulkAction ? pendingBulkAction.charAt(0).toUpperCase() + pendingBulkAction.slice(1) : '' })"
      @confirm="confirmBulkAction"
      @cancel="showBulkConfirm = false"
    />

    <!-- Per-service fleet action confirmation -->
    <RestartConfirmDialog
      :show="showFleetServiceConfirm"
      :title="fleetServiceConfirmTitle"
      :message="fleetServiceConfirmMessage"
      :confirmButtonText="fleetServiceConfirmButtonText"
      @confirm="confirmFleetServiceAction"
      @cancel="showFleetServiceConfirm = false"
    />
  </div>
</template>
