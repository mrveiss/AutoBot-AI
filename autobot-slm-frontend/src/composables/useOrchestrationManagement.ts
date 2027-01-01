// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Unified Orchestration Management Composable (Issue #850 Phase 3)
 *
 * Combines:
 * - Service definitions, fleet status and bulk actions (#838)
 * - Fleet services API (per-node service control from Phase 1)
 * - Fleet store integration
 * - WebSocket management for real-time updates
 *
 * Provides single interface for all orchestration operations.
 */

import { ref, computed, readonly, reactive } from 'vue'
import { makeAxiosCompatClient } from '@/utils/slmApiCompat'
import { errorText } from '@/utils/errorText'
import { useFleetStore } from '@/stores/fleet'
import { useSlmWebSocket } from '@/composables/useSlmWebSocket'
import { createLogger } from '@autobot/ui'
import {
  extractErrorMessage,
  useOrchestrationActions,
} from '@/composables/useOrchestrationActions'
import type { ServiceDefinition, FleetStatusResponse } from '@/types/orchestration'
import type { components } from '@/types/generated/api'

const logger = createLogger('useOrchestrationManagement')

// SLM backend transport: the canonical `slmApiClient` behind the axios-shaped
// facade (#13079/#13140). This composable used to hold its own
// `axios.create({ baseURL: getSlmApiBase(), timeout: 30000 })` with a
// `sessionStorage`-only bearer interceptor and no 401 handling. `slmApiClient`
// supplies the sessionStorage->localStorage token fallback (ApiClient.ts:113),
// an equivalent env-sourced 30s budget (:44-48) and the 401 session teardown
// (:128-151). Endpoints stay relative to the API base, resolved by the client
// via `getSlmApiBase()` (:104).
const client = makeAxiosCompatClient()

// =============================================================================
// Additional Type Definitions (Fleet Services)
// =============================================================================

// GET /api/orchestration/fleet/services -> FleetServiceStatus.nodes
// (autobot-slm-backend/api/orchestration.py:102)
export type FleetServiceNodeStatus = components['schemas']['FleetServiceNodeStatus']

export interface FleetServiceStatus {
  service_name: string
  category: string
  nodes: FleetServiceNodeStatus[]
  running_count: number
  stopped_count: number
  failed_count: number
  total_nodes: number
}

export interface FleetServicesResponse {
  services: FleetServiceStatus[]
  total_services: number
}

// =============================================================================
// Composable
// =============================================================================

export function useOrchestrationManagement() {
  // Initialize dependencies
  const fleetStore = useFleetStore()
  const { connect, subscribeAll, onServiceStatus, connected } = useSlmWebSocket()

  // ===========================================================================
  // Reactive State
  // ===========================================================================

  // Service definitions and fleet status
  const serviceDefinitions = ref<ServiceDefinition[]>([])
  const fleetStatus = ref<FleetStatusResponse | null>(null)

  // Fleet services (per-node detail)
  const fleetServices = ref<FleetServiceStatus[]>([])
  const totalFleetServices = ref(0)

  // Loading and error states
  const loading = ref(false)
  const readError = ref<string | null>(null)
  const lastRefresh = ref<Date | null>(null)

  // Action tracking
  const actionInProgress = ref(false)
  const activeAction = ref<{
    nodeId: string
    serviceName: string
    action: string
  } | null>(null)

  // Actions, and what a refused or failed one says; the reads below never clear it
  const { actionError, ...actions } = useOrchestrationActions(loading, fetchFleetStatus)
  const error = computed(() => actionError.value ?? readError.value)

  // ===========================================================================
  // Computed Properties
  // ===========================================================================

  const serviceDefinitionCount = computed(() => serviceDefinitions.value.length)
  const healthyCount = computed(() => fleetStatus.value?.healthy_count ?? 0)
  const unhealthyCount = computed(() => fleetStatus.value?.unhealthy_count ?? 0)

  // Aggregate counts from fleet services
  const totalRunning = computed(() =>
    fleetServices.value.reduce((sum, svc) => sum + svc.running_count, 0)
  )
  const totalStopped = computed(() =>
    fleetServices.value.reduce((sum, svc) => sum + svc.stopped_count, 0)
  )
  const totalFailed = computed(() =>
    fleetServices.value.reduce((sum, svc) => sum + svc.failed_count, 0)
  )

  // ===========================================================================
  // Service Definitions API
  // ===========================================================================

  async function fetchServiceDefinitions(): Promise<ServiceDefinition[] | null> {
    loading.value = true
    readError.value = null

    try {
      const response = await client.get<ServiceDefinition[]>('/orchestration/services')
      serviceDefinitions.value = response.data
      lastRefresh.value = new Date()
      return response.data
    } catch (e) {
      readError.value = extractErrorMessage(e, 'Failed to fetch service definitions')
      logger.error('Failed to fetch service definitions:', e)
      return null
    } finally {
      loading.value = false
    }
  }

  async function fetchServiceDefinition(
    serviceName: string
  ): Promise<ServiceDefinition | null> {
    try {
      const response = await client.get<ServiceDefinition>(
        `/orchestration/services/${serviceName}`
      )
      return response.data
    } catch (e) {
      readError.value = extractErrorMessage(e, 'Failed to fetch service definition')
      logger.error(`Failed to fetch service definition ${serviceName}:`, e)
      return null
    }
  }

  // ===========================================================================
  // Fleet Status API
  // ===========================================================================

  async function fetchFleetStatus(): Promise<FleetStatusResponse | null> {
    loading.value = true
    readError.value = null

    try {
      const response = await client.get<FleetStatusResponse>('/orchestration/status')
      fleetStatus.value = response.data
      lastRefresh.value = new Date()
      return response.data
    } catch (e) {
      readError.value = extractErrorMessage(e, 'Failed to fetch fleet status')
      logger.error('Failed to fetch fleet status:', e)
      return null
    } finally {
      loading.value = false
    }
  }

  // ===========================================================================
  // Fleet Services API (Phase 1 new endpoints)
  // ===========================================================================

  async function fetchFleetServices(): Promise<FleetServicesResponse | null> {
    loading.value = true
    readError.value = null
    logger.info('Fetching fleet services from /fleet/services')

    try {
      const response = await client.get<FleetServicesResponse>(
        '/fleet/services'
      )
      logger.info('Fleet services response:', {
        serviceCount: response.data.services?.length,
        totalServices: response.data.total_services,
      })
      fleetServices.value = response.data.services ?? [] // may be omitted; keep the array invariant (#18802)
      totalFleetServices.value = response.data.total_services
      lastRefresh.value = new Date()
      return response.data
    } catch (e) {
      // Same reason as `extractErrorMessage`: the compat adapter's rejection is
      // axios-shaped but not an axios instance. `statusText` is not carried on
      // that shape (the underlying `Response` is consumed as JSON), so the HTTP
      // status + body are logged and the text status is dropped.
      const httpError = e as { response?: { status?: number; data?: unknown } }
      if (httpError?.response?.status !== undefined) {
        const { status, data } = httpError.response
        logger.error('Fleet services API error:', { status, data, message: errorText(e) })
      } else {
        logger.error('Failed to fetch fleet services:', e)
      }
      readError.value = extractErrorMessage(e, 'Failed to fetch fleet services')
      return null
    } finally {
      loading.value = false
      logger.info('Fleet services loading complete, loading=false')
    }
  }

  // ===========================================================================
  // WebSocket Integration
  // ===========================================================================

  /**
   * Apply a single service's status update, received over the WebSocket, to
   * the in-memory `fleetServices` list — mirrors ServicesView.vue's
   * `handleServiceStatusUpdate` (#15224) so the per-node tab reflects live
   * status instead of only showing it at the next poll/manual refresh.
   */
  function applyServiceStatusUpdate(
    nodeId: string,
    data: { service_name: string; status: string }
  ): void {
    const service = fleetServices.value.find((s) => s.service_name === data.service_name)
    if (!service) return

    const nodeInfo = service.nodes.find((n) => n.node_id === nodeId)
    if (!nodeInfo) return

    nodeInfo.status = data.status
    service.running_count = service.nodes.filter((n) => n.status === 'running').length
    service.stopped_count = service.nodes.filter((n) => n.status === 'stopped').length
    service.failed_count = service.nodes.filter((n) => n.status === 'failed').length
  }

  function initializeWebSocket(
    onStatusUpdate?: (nodeId: string, data: { service_name: string; status: string }) => void
  ): void {
    connect()
    subscribeAll()

    onServiceStatus((nodeId, data) => {
      applyServiceStatusUpdate(nodeId, data)
      onStatusUpdate?.(nodeId, data)
    })
  }

  // ===========================================================================
  // Utility Methods
  // ===========================================================================

  function clearError(): void {
    actionError.value = null
    readError.value = null
  }

  function reset(): void {
    serviceDefinitions.value = []
    fleetStatus.value = null
    fleetServices.value = []
    totalFleetServices.value = 0
    loading.value = false
    clearError()
    lastRefresh.value = null
    actionInProgress.value = false
    activeAction.value = null
  }

  function setActiveAction(nodeId: string, serviceName: string, action: string): void {
    actionInProgress.value = true
    activeAction.value = { nodeId, serviceName, action }
  }

  function clearActiveAction(): void {
    actionInProgress.value = false
    activeAction.value = null
  }

  // ===========================================================================
  // Return Public API
  // ===========================================================================

  return reactive({
    // State (auto-unwrapped via reactive() so template/computed can access values directly)
    serviceDefinitions: readonly(serviceDefinitions),
    fleetStatus: readonly(fleetStatus),
    fleetServices: readonly(fleetServices),
    totalFleetServices: readonly(totalFleetServices),
    loading: readonly(loading),
    error: readonly(error),
    lastRefresh: readonly(lastRefresh),
    actionInProgress: readonly(actionInProgress),
    activeAction: readonly(activeAction),
    connected,

    // Computed
    serviceDefinitionCount,
    healthyCount,
    unhealthyCount,
    totalRunning,
    totalStopped,
    totalFailed,

    // Service definitions
    fetchServiceDefinitions,
    fetchServiceDefinition,

    // Fleet status
    fetchFleetStatus,

    // Fleet services
    fetchFleetServices,

    // Every action: service, fleet-wide, migration, category, bulk
    ...actions,

    // WebSocket
    initializeWebSocket,
    applyServiceStatusUpdate,

    // Utilities
    clearError,
    reset,
    setActiveAction,
    clearActiveAction,

    // Fleet store access
    fleetStore,
  })
}
