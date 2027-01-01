// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Fleet Store
 *
 * Pinia store for global fleet state management.
 * Node management: CRUD operations and enrollment. Certificates, events and updates are in
 * `fleetDetails.ts`, the NPU workers in `fleetNpu.ts`, what they share in `fleetContext.ts`.
 */

import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import type {
  SLMNode,
  NodeHealth,
  FleetSummary,
  NodeHealthStatus,
  NodeRole,
  NodeCreate,
  NodeUpdate,
  ConnectionTestResult,
  NodeEvent,
  CertificateResponse,
  RoleInfo,
} from '@/types/slm'
import { useSlmApi } from '@/composables/useSlmApi'
import { PartialListError } from '@/utils/fetchAllPages'
import { createReadGuard, recorded, refreshAfter, reportError, storeNode } from './fleetContext'
import type { FleetContext } from './fleetContext'
import { createFleetDetails } from './fleetDetails'
import { createFleetNpu } from './fleetNpu'
import { incompleteOf, nodeNotFoundError, toNodeMap } from './fleetHelpers'
import type { NodeListIncomplete } from './fleetHelpers'

export const useFleetStore = defineStore('fleet', () => {
  const api = useSlmApi()

  // ============================================================
  // State
  // ============================================================

  const nodes = ref<Map<string, SLMNode>>(new Map())
  const isLoading = ref(false)
  const error = ref<string | null>(null)
  const lastRefresh = ref<Date | null>(null)
  /** Set when the node list held is not the whole fleet (#21584); null when it is. */
  const incomplete = ref<NodeListIncomplete | null>(null)
  /** Why the last node-list read failed outright; null after a read that succeeded, empty or not. */
  const nodesError = ref<string | null>(null)
  /** The failed list read followed a change: `refreshError` tells that failure. */
  const nodesErrorAfterChange = ref(false)
  /** Set when a change succeeded but the read after it failed (#21849). */
  const refreshError = ref<string | null>(null)

  /** Currently selected node for detail view */
  const selectedNode = ref<SLMNode | null>(null)

  /** Available roles from the backend */
  const availableRoles = ref<RoleInfo[]>([])

  const ctx: FleetContext = { api, nodes, selectedNode, error, refreshError, reads: createReadGuard() }
  const details = createFleetDetails(ctx, readNode)
  const npu = createFleetNpu(ctx)

  // ============================================================
  // Getters
  // ============================================================

  const nodeList = computed(() => Array.from(nodes.value.values()))

  const fleetSummary = computed<FleetSummary>(() => {
    let healthy = 0
    let degraded = 0
    let unhealthy = 0
    let offline = 0

    for (const node of nodes.value.values()) {
      switch (node.status as string) { // a failed enrollment writes 'unhealthy'
        case 'online':
          healthy++
          break
        case 'degraded':
          degraded++
          break
        case 'error':
        case 'unhealthy':
          unhealthy++
          break
        case 'offline':
        case 'pending':
        case 'enrolling':
          offline++
          break
        default:
          offline++
      }
    }

    return {
      total_nodes: nodes.value.size,
      healthy_nodes: healthy,
      degraded_nodes: degraded,
      unhealthy_nodes: unhealthy,
      offline_nodes: offline,
    }
  })

  const overallHealth = computed<NodeHealthStatus>(() => {
    const summary = fleetSummary.value
    if (summary.total_nodes === 0) return 'unknown'
    if (summary.unhealthy_nodes > 0 || summary.offline_nodes > 0) return 'unhealthy'
    if (summary.degraded_nodes > 0) return 'degraded'
    return 'healthy'
  })

  /** Get events for currently selected node */
  const selectedNodeEvents = computed<NodeEvent[]>(() => {
    if (!selectedNode.value) return []
    return details.state.nodeEvents.value.get(selectedNode.value.node_id) || []
  })

  /** Get certificate info for currently selected node */
  const selectedNodeCertificate = computed<CertificateResponse | null>(() => {
    if (!selectedNode.value) return null
    return details.state.certificateStatus.value.get(selectedNode.value.node_id) || null
  })

  // ============================================================
  // Actions - Roles
  // ============================================================

  /** Fetch available roles from API */
  function fetchRoles(): Promise<RoleInfo[]> {
    const current = ctx.reads.claim('roles')
    return recorded(ctx, 'fleet.errors.roles', async () => {
      const roles = await api.getRoles()
      if (current()) availableRoles.value = roles
      return roles
    })
  }

  // ============================================================
  // Actions - Node Fetching
  // ============================================================

  /** Point the selection at the current entry of the selected node; a node that is gone clears it. */
  function resolveSelection(partial: boolean): void {
    const selected = selectedNode.value
    if (!selected) return
    const entry = nodes.value.get(selected.node_id)
    // A partial list says nothing about a node it does not hold.
    selectedNode.value = entry ?? (partial ? selected : null)
  }

  /**
   * Fetch all nodes from API. Only the newest call writes; an overlapped one resolves quietly.
   */
  async function fetchNodes(afterChange = false): Promise<void> {
    const current = ctx.reads.claim('nodes')
    isLoading.value = true
    error.value = nodesError.value = refreshError.value = null

    try {
      const loaded = toNodeMap(await api.getNodes())
      if (!current()) return
      nodes.value = loaded
      resolveSelection(false)
      incomplete.value = null
      lastRefresh.value = new Date()
    } catch (err) {
      if (!current()) return // superseded
      // #21584: a partial read is a flagged result, not a failure; an outright failure keeps `incomplete` as it was.
      if (err instanceof PartialListError) {
        incomplete.value = incompleteOf(err)
        nodes.value = toNodeMap(err.items as SLMNode[]) // usable data: `incomplete` is the signal, not `error`
        resolveSelection(true)
        return
      }
      // A rejection that is not an Error says nothing a reader can use: the translated fallback stands.
      reportError(ctx, err instanceof Error ? err : null, 'fleetOverview.loadFailedUnknown')
      nodesErrorAfterChange.value = afterChange // set first: the shell reads it with the failure
      nodesError.value = error.value
      throw err
    } finally {
      if (current()) isLoading.value = false
    }
  }

  /** Read the node list again after a change that succeeded. */
  function reloadNodes(): Promise<void> {
    return refreshAfter(ctx, ctx.reads.sinceReset(), () => fetchNodes(true))
  }

  async function readNode(nodeId: string): Promise<SLMNode> {
    const current = ctx.reads.claim('node', nodeId)
    const node = await api.getNode(nodeId)
    if (current()) storeNode(ctx, node)
    return node
  }

  /** Refresh a single node from API */
  function refreshNode(nodeId: string): Promise<SLMNode> {
    return recorded(ctx, 'fleet.errors.refreshNode', () => readNode(nodeId))
  }

  // ============================================================
  // Actions - Node Selection
  // ============================================================

  /**
   * Select a node for detail view
   */
  function selectNode(nodeId: string | null): void {
    if (nodeId === null) {
      selectedNode.value = null
      return
    }

    const node = nodes.value.get(nodeId)
    selectedNode.value = node || null
  }

  // ============================================================
  // Actions - Local State Updates
  // ============================================================

  /**
   * Update node in local state (no API call)
   */
  function setNodeLocal(node: SLMNode): void {
    storeNode(ctx, node)
  }

  /**
   * Update node health in local state
   */
  function updateNodeHealth(nodeId: string, health: NodeHealth): void {
    const node = nodes.value.get(nodeId)
    if (node) {
      node.health = health
      node.status = health.status === 'healthy' ? 'online' :
                    health.status === 'degraded' ? 'degraded' :
                    health.status === 'unhealthy' ? 'error' : 'offline'
      storeNode(ctx, { ...node })
    }
  }

  /**
   * Update node status in local state
   */
  function updateNodeStatus(nodeId: string, status: string): void {
    const node = nodes.value.get(nodeId)
    if (node) {
      node.status = status as SLMNode['status']
      storeNode(ctx, { ...node })
    }
  }

  /**
   * Get node by ID from local state
   */
  function getNode(nodeId: string): SLMNode | undefined {
    return nodes.value.get(nodeId)
  }

  /**
   * Remove node from local state (no API call)
   */
  function removeNodeLocal(nodeId: string): void {
    nodes.value.delete(nodeId)

    // Clear selected if it was this node
    if (selectedNode.value?.node_id === nodeId) {
      selectedNode.value = null
    }

    clearNodeCache(nodeId)
  }

  // ============================================================
  // Actions - Node CRUD (API calls)
  // ============================================================

  /** Register a new node */
  async function registerNode(data: NodeCreate): Promise<SLMNode> {
    const held = ctx.reads.sinceReset()
    const node = await recorded(ctx, 'fleet.errors.register', () => api.registerNode(data))
    if (held()) storeNode(ctx, node)
    return node
  }

  /** Delete a node via API and remove from local state */
  async function deleteNode(nodeId: string): Promise<void> {
    const held = ctx.reads.sinceReset()
    await recorded(ctx, 'fleet.errors.delete', () => api.deleteNode(nodeId))
    if (held()) removeNodeLocal(nodeId)
  }

  /** Update node details via API */
  async function updateNode(nodeId: string, data: NodeUpdate): Promise<SLMNode> {
    const held = ctx.reads.sinceReset()
    const node = await recorded(ctx, 'fleet.errors.update', () => api.updateNode(nodeId, data))
    if (held()) storeNode(ctx, node)
    return node
  }

  /** Update node roles via API */
  async function updateNodeRoles(nodeId: string, roles: NodeRole[]): Promise<SLMNode> {
    const held = ctx.reads.sinceReset()
    const node = await recorded(ctx, 'fleet.errors.updateRoles', () => api.updateNodeRoles(nodeId, roles))
    if (held()) storeNode(ctx, node)
    return node
  }

  // ============================================================
  // Actions - Enrollment and Connection Testing
  // ============================================================

  /**
   * Start enrollment process for a node
   * Sets status to 'enrolling' optimistically
   */
  async function enrollNode(nodeId: string, sshPassword?: string): Promise<void> {
    const held = ctx.reads.sinceReset()
    // Optimistic update
    updateNodeStatus(nodeId, 'enrolling')
    refreshError.value = null

    try {
      await api.enrollNode(nodeId, sshPassword)
    } catch (err) {
      if (!held()) throw err
      // Revert on failure - fetch fresh state
      await readNode(nodeId).catch(() => {
        // If refresh also fails, set to unhealthy
        updateNodeStatus(nodeId, 'unhealthy')
      })
      if (held()) reportError(ctx, err, 'fleet.errors.enroll')
      throw err
    }
    // The node is enrolled; a failed read of its status does not undo that.
    await refreshAfter(ctx, held, () => readNode(nodeId))
  }

  /**
   * Test SSH connection to a node
   */
  async function testConnection(nodeId: string): Promise<ConnectionTestResult> {
    const node = nodes.value.get(nodeId)
    if (!node) {
      throw nodeNotFoundError(nodeId)
    }

    return recorded(ctx, 'fleet.errors.testConnection', () =>
      api.testConnection({
        ip_address: node.ip_address,
        // Left out when the node has none, so the backend's configured default applies (#23436).
        ssh_user: node.ssh_user || undefined,
        ssh_port: node.ssh_port || undefined,
        auth_method: node.auth_method || 'password',
      })
    )
  }

  // ============================================================
  // Actions - Cache Management
  // ============================================================

  /** Clear all cached data for a node; reads under way for it no longer write. */
  function clearNodeCache(nodeId: string): void {
    ctx.reads.drop(nodeId)
    details.clearNode(nodeId)
    npu.clearNode(nodeId)
  }

  /** Clear the events, certificate and update caches; reads under way for a node no longer write. */
  function clearAllCaches(): void {
    ctx.reads.dropNodes()
    details.clearCaches()
  }

  /** Reset store to initial state */
  function $reset(): void {
    ctx.reads.dropAll() // an in-flight read must not repopulate
    nodes.value.clear()
    isLoading.value = false
    error.value = nodesError.value = refreshError.value = null
    lastRefresh.value = null
    incomplete.value = null
    selectedNode.value = null
    availableRoles.value = []
    details.reset()
    npu.reset()
  }

  return {
    // State
    nodes,
    isLoading,
    error,
    refreshError,
    lastRefresh,
    incomplete,
    nodesError,
    nodesErrorAfterChange,
    selectedNode,
    availableRoles,
    ...details.state,
    ...npu.state,

    // Getters
    nodeList,
    fleetSummary,
    overallHealth,
    selectedNodeEvents,
    selectedNodeCertificate,

    // Actions - Roles
    fetchRoles,

    // Actions - Node Fetching
    fetchNodes,
    reloadNodes,
    refreshNode,

    // Actions - Node Selection
    selectNode,

    // Actions - Local State Updates
    setNodeLocal,
    updateNodeHealth,
    updateNodeStatus,
    getNode,
    removeNodeLocal,

    // Actions - Node CRUD (API)
    registerNode,
    deleteNode,
    updateNode,
    updateNodeRoles,

    // Actions - Enrollment & Connection
    enrollNode,
    testConnection,

    // Actions - Certificates, events, updates and the NPU workers
    ...details.actions,
    ...npu.actions,

    // Actions - Cache Management
    clearNodeCache,
    clearAllCaches,
    $reset,
  }
})
