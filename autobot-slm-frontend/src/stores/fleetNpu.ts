// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** Fleet store part (#21849): the NPU workers (#255, #590). */

import { computed, ref } from 'vue'
import type {
  NodeRole,
  NPUFleetMetrics,
  NPULoadBalancingConfig,
  NPULoadBalancingState,
  NPUNodeStatus,
  NPUWorkerConfig,
  NPUWorkerMetrics,
  SLMNode,
} from '@/types/slm'
import { recorded, refreshAfter, storeNode, type FleetContext } from './fleetContext'
import { nodeNotFoundError } from './fleetHelpers'

export function createFleetNpu(ctx: FleetContext) {
  /** NPU status by node ID (#255). */
  const npuCapabilities = ref<Map<string, NPUNodeStatus>>(new Map())
  const npuLoadBalancingConfig = ref<NPULoadBalancingConfig | null>(null)
  const npuFleetMetrics = ref<NPUFleetMetrics | null>(null)
  const npuWorkerConfigs = ref<Map<string, NPUWorkerConfig>>(new Map())

  const all = computed<SLMNode[]>(() => Array.from(ctx.nodes.value.values()))
  const npuNodes = computed(() => all.value.filter((node) => node.roles.includes('npu-worker')))
  const nonNpuNodes = computed(() => all.value.filter((node) => !node.roles.includes('npu-worker')))

  function fetchNpuNodes(): Promise<NPUNodeStatus[]> {
    const current = ctx.reads.claim('npuNodes')
    return recorded(ctx, 'fleet.errors.npuNodes', async () => {
      const statuses = await ctx.api.getNpuNodes()
      if (current()) npuCapabilities.value = new Map(statuses.map((status) => [status.node_id, status]))
      return statuses
    })
  }

  async function readStatus(nodeId: string): Promise<NPUNodeStatus> {
    const current = ctx.reads.claim('npuStatus', nodeId)
    const status = await ctx.api.getNpuStatus(nodeId)
    if (current()) npuCapabilities.value.set(nodeId, status)
    return status
  }

  const fetchNpuStatus = (nodeId: string): Promise<NPUNodeStatus> =>
    recorded(ctx, 'fleet.errors.npuStatus', () => readStatus(nodeId))

  async function fetchAllNpuStatus(): Promise<void> {
    await Promise.all(npuNodes.value.map((node) => fetchNpuStatus(node.node_id)))
  }

  /** The server's own `success`: false means the worker gave no answer. A failed request throws. */
  function triggerNpuDetection(nodeId: string, force: boolean = false): Promise<boolean> {
    const current = ctx.reads.claim('npuStatus', nodeId)
    return recorded(ctx, 'fleet.errors.npuDetection', async () => {
      const result = await ctx.api.triggerNpuDetection(nodeId, force)
      const existing = npuCapabilities.value.get(nodeId)
      if (current() && result.success && result.capabilities && existing) {
        npuCapabilities.value.set(nodeId, { ...existing, capabilities: result.capabilities, detectionStatus: 'detected' })
      }
      return result.success
    })
  }

  function getNpuStatus(nodeId: string): NPUNodeStatus | undefined {
    return npuCapabilities.value.get(nodeId)
  }

  /** Change the roles of the entry as it is now: a refresh may have replaced it, a delete removed it. */
  function patchRoles(node: SLMNode, change: (roles: NodeRole[]) => NodeRole[]): SLMNode {
    const current = ctx.nodes.value.get(node.node_id)
    const base = current ?? node
    const updated: SLMNode = { ...base, roles: change(base.roles as NodeRole[]) }
    if (current) storeNode(ctx, updated)
    return updated
  }

  /** The NPU role routes answer `success: false` with the reason in `message`. */
  function roleChange(fallbackKey: string, request: () => Promise<{ success: boolean; message: string; detection_triggered?: boolean }>) {
    return recorded(ctx, fallbackKey, async () => {
      const result = await request()
      if (!result.success) throw new Error(result.message)
      return result
    })
  }

  async function assignNpuRole(nodeId: string): Promise<SLMNode> {
    const node = ctx.nodes.value.get(nodeId)
    if (!node) throw nodeNotFoundError(nodeId)
    const held = ctx.reads.sinceReset()
    ctx.refreshError.value = null
    const result = await roleChange('fleet.errors.assignNpu', () => ctx.api.assignNpuRole(nodeId))
    const updated = patchRoles(node, (roles) => [...roles.filter((r) => r !== 'npu-worker'), 'npu-worker'])
    if (result.detection_triggered) await refreshAfter(ctx, held, () => readStatus(nodeId))
    return updated
  }

  async function removeNpuRole(nodeId: string): Promise<SLMNode> {
    const node = ctx.nodes.value.get(nodeId)
    if (!node) throw nodeNotFoundError(nodeId)
    await roleChange('fleet.errors.removeNpu', () => ctx.api.removeNpuRole(nodeId))
    ctx.reads.claim('npuStatus', nodeId) // a status read under way is of the role that is gone
    ctx.reads.claim('npuConfig', nodeId)
    npuCapabilities.value.delete(nodeId)
    npuWorkerConfigs.value.delete(nodeId)
    return patchRoles(node, (roles) => roles.filter((r) => r !== 'npu-worker'))
  }

  async function updateNpuLoadBalancing(config: NPULoadBalancingConfig): Promise<void> {
    const current = ctx.reads.claim('npuBalancing')
    await recorded(ctx, 'fleet.errors.saveLoadBalancing', () => ctx.api.updateNpuLoadBalancing(config))
    if (current()) npuLoadBalancingConfig.value = config
  }

  function fetchNpuLoadBalancing(): Promise<NPULoadBalancingState> {
    const current = ctx.reads.claim('npuBalancing')
    return recorded(ctx, 'fleet.errors.loadBalancing', async () => {
      const config = await ctx.api.getNpuLoadBalancing()
      if (current()) npuLoadBalancingConfig.value = config
      return config
    })
  }

  function fetchNpuFleetMetrics(): Promise<NPUFleetMetrics> {
    const current = ctx.reads.claim('npuMetrics')
    return recorded(ctx, 'fleet.errors.npuMetrics', async () => {
      const metrics = await ctx.api.getNpuFleetMetrics()
      if (current()) npuFleetMetrics.value = metrics
      return metrics
    })
  }

  const fetchNpuNodeMetrics = (nodeId: string): Promise<NPUWorkerMetrics> =>
    recorded(ctx, 'fleet.errors.npuNodeMetrics', () => ctx.api.getNpuNodeMetrics(nodeId))

  function fetchNpuWorkerConfig(nodeId: string): Promise<NPUWorkerConfig> {
    const current = ctx.reads.claim('npuConfig', nodeId)
    return recorded(ctx, 'fleet.errors.npuConfig', async () => {
      const config = await ctx.api.getNpuWorkerConfig(nodeId)
      if (current()) npuWorkerConfigs.value.set(nodeId, config)
      return config
    })
  }

  function updateNpuWorkerConfig(nodeId: string, config: NPUWorkerConfig): Promise<boolean> {
    const current = ctx.reads.claim('npuConfig', nodeId)
    return recorded(ctx, 'fleet.errors.saveNpuConfig', async () => {
      const result = await ctx.api.updateNpuWorkerConfig(nodeId, config)
      if (current() && result.success) npuWorkerConfigs.value.set(nodeId, result.config)
      return result.success
    })
  }

  function clearNode(nodeId: string): void {
    npuCapabilities.value.delete(nodeId)
    npuWorkerConfigs.value.delete(nodeId)
  }

  function reset(): void {
    npuCapabilities.value.clear()
    npuWorkerConfigs.value.clear()
    npuFleetMetrics.value = null
    npuLoadBalancingConfig.value = null
  }

  return {
    state: { npuCapabilities, npuLoadBalancingConfig, npuFleetMetrics, npuWorkerConfigs, npuNodes, nonNpuNodes },
    actions: {
      fetchNpuNodes,
      fetchNpuStatus,
      fetchAllNpuStatus,
      triggerNpuDetection,
      getNpuStatus,
      assignNpuRole,
      removeNpuRole,
      updateNpuLoadBalancing,
      fetchNpuLoadBalancing,
      fetchNpuFleetMetrics,
      fetchNpuNodeMetrics,
      fetchNpuWorkerConfig,
      updateNpuWorkerConfig,
    },
    clearNode,
    reset,
  }
}
