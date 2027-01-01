// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** Fleet store part (#21849): certificates, events, updates and the fleet-wide update summary. */

import { computed, ref } from 'vue'
import { isHttpError } from '@autobot/ui'
import type {
  CertificateResponse,
  FleetUpdateSummary,
  NodeEvent,
  NodeEventFilters,
  NodeUpdateCheckResponse,
  NodeUpdateRecord,
  NodeUpdateSummary,
} from '@/types/slm'
import { recorded, refreshAfter, reportError, type FleetContext } from './fleetContext'
import { reconcileUpdateSummary, type LiveScan } from './fleetHelpers'

export function createFleetDetails(ctx: FleetContext, readNode: (nodeId: string) => Promise<unknown>) {
  const nodeEvents = ref<Map<string, NodeEvent[]>>(new Map())
  const certificateStatus = ref<Map<string, CertificateResponse>>(new Map())
  const nodeUpdates = ref<Map<string, NodeUpdateRecord[]>>(new Map())
  /** Fleet-wide update summary (#682); null until one was read. */
  const fleetUpdateSummary = ref<FleetUpdateSummary | null>(null)
  /** Live checks since the newest summary read began: that read may be older than they are. */
  const liveScans = new Map<string, LiveScan>()

  const nodesNeedingUpdates = computed(() => fleetUpdateSummary.value?.nodes_needing_updates ?? 0)

  function getNodeUpdateSummary(nodeId: string): NodeUpdateSummary | undefined {
    return fleetUpdateSummary.value?.nodes.find((n) => n.node_id === nodeId)
  }

  /** Put a live check into the summary (#11964), also into one that is still being read. */
  function reconcileNodeUpdateSummary(nodeId: string, systemUpdates: number, codeUpdateAvailable: boolean, codeStatus: string): void {
    const hostname = ctx.nodes.value.get(nodeId)?.hostname ?? nodeId
    const scan: LiveScan = { nodeId, hostname, systemUpdates, codeUpdateAvailable, codeStatus }
    liveScans.set(nodeId, scan)
    reconcileUpdateSummary(fleetUpdateSummary.value, scan)
  }

  /** On a failure the summary read before stays, and the error is thrown. */
  async function fetchFleetUpdateSummary(): Promise<FleetUpdateSummary> {
    const current = ctx.reads.claim('updateSummary')
    liveScans.clear()
    try {
      const summary = await ctx.api.getFleetUpdateSummary()
      if (current()) {
        liveScans.forEach((scan) => reconcileUpdateSummary(summary, scan))
        fleetUpdateSummary.value = summary
      }
      return summary
    } catch (err) {
      if (current()) reportError(ctx, err, 'fleet.errors.updateSummary')
      throw err
    }
  }

  /** A 404 is the server saying there is no certificate, which is the empty value. */
  async function readCertificate(nodeId: string): Promise<CertificateResponse | null> {
    const current = ctx.reads.claim('certificate', nodeId)
    try {
      const certificate = await ctx.api.getCertificateStatus(nodeId)
      if (current()) certificateStatus.value.set(nodeId, certificate)
      return certificate
    } catch (err) {
      if (!isHttpError(err) || err.status !== 404) throw err
      if (current()) certificateStatus.value.delete(nodeId)
      return null
    }
  }

  async function readUpdates(nodeId: string): Promise<NodeUpdateCheckResponse> {
    const current = ctx.reads.claim('updates', nodeId)
    const result = await ctx.api.checkUpdates(nodeId)
    if (current()) {
      nodeUpdates.value.set(nodeId, result.updates)
      reconcileNodeUpdateSummary(nodeId, result.total, result.code_update_available, result.code_status)
    }
    return result
  }

  const checkNodeCertificate = (nodeId: string): Promise<CertificateResponse | null> =>
    recorded(ctx, 'fleet.errors.certificate', () => readCertificate(nodeId))

  async function renewNodeCertificate(nodeId: string): Promise<void> {
    const held = ctx.reads.sinceReset()
    ctx.refreshError.value = null
    await recorded(ctx, 'fleet.errors.renewCertificate', () => ctx.api.renewCertificate(nodeId))
    await refreshAfter(ctx, held, () => readCertificate(nodeId))
  }

  async function deployNodeCertificate(nodeId: string): Promise<void> {
    const held = ctx.reads.sinceReset()
    ctx.refreshError.value = null
    await recorded(ctx, 'fleet.errors.deployCertificate', () => ctx.api.deployCertificate(nodeId))
    await refreshAfter(ctx, held, () => readCertificate(nodeId))
  }

  function getNodeEvents(nodeId: string, filters?: NodeEventFilters): Promise<NodeEvent[]> {
    const current = ctx.reads.claim('events', nodeId)
    return recorded(ctx, 'fleet.errors.events', async () => {
      const events = await ctx.api.getNodeEvents(nodeId, filters)
      if (current()) nodeEvents.value.set(nodeId, events)
      return events
    })
  }

  /** The full answer, so callers get `code_update_available` and `code_status` (#11964). */
  const checkNodeUpdates = (nodeId: string): Promise<NodeUpdateCheckResponse> =>
    recorded(ctx, 'fleet.errors.checkUpdates', () => readUpdates(nodeId))

  async function applyNodeUpdates(nodeId: string, updateIds: string[]): Promise<{ applied: string[]; failed: string[] }> {
    const held = ctx.reads.sinceReset()
    ctx.refreshError.value = null
    const result = await recorded(ctx, 'fleet.errors.applyUpdates', () => ctx.api.applyUpdates(nodeId, updateIds))
    await refreshAfter(ctx, held, () => readUpdates(nodeId), () => readNode(nodeId))
    return { applied: result.applied_updates, failed: result.failed_updates }
  }

  /** Forget what is held for one node. */
  function clearNode(nodeId: string): void {
    nodeEvents.value.delete(nodeId)
    certificateStatus.value.delete(nodeId)
    nodeUpdates.value.delete(nodeId)
    liveScans.delete(nodeId)
  }

  function clearCaches(): void {
    nodeEvents.value.clear()
    certificateStatus.value.clear()
    nodeUpdates.value.clear()
  }

  function reset(): void {
    clearCaches()
    liveScans.clear()
    fleetUpdateSummary.value = null
  }

  return {
    state: { nodeEvents, certificateStatus, nodeUpdates, fleetUpdateSummary, nodesNeedingUpdates },
    actions: {
      fetchFleetUpdateSummary,
      getNodeUpdateSummary,
      reconcileNodeUpdateSummary,
      checkNodeCertificate,
      renewNodeCertificate,
      deployNodeCertificate,
      getNodeEvents,
      checkNodeUpdates,
      applyNodeUpdates,
    },
    clearNode,
    clearCaches,
    reset,
  }
}
