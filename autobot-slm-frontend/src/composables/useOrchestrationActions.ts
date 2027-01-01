// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Every orchestration action (start, stop, restart, migrate, bulk) and the one rule for its answer.
 *
 * Part of `useOrchestrationManagement`, which is the only caller: pages use that composable, not this file.
 *
 * An action can be refused with HTTP 200 (#15224), in two shapes: `success: false`, or a `failure_count`
 * above zero for the three fleet-wide bulk routes. `run` turns both into `actionError`, which the reads
 * do not clear, so a refresh cannot remove a failure the operator has not seen.
 */

import { ref, type Ref } from 'vue'
import i18n from '@/i18n'
import { makeAxiosCompatClient } from '@/utils/slmApiCompat'
import { createLogger } from '@autobot/ui'
import type {
  ServiceActionRequest,
  ServiceMigrateRequest,
  ServiceActionResponse,
  ServiceCategoryUpdate,
  BulkActionRequest,
  BulkActionResponse,
} from '@/types/orchestration'
import type {
  RestartAllServicesRequest,
  RestartAllServicesResponse,
  RestartServiceResult,
} from '@/types/api-responses'

const logger = createLogger('useOrchestrationActions')
const client = makeAxiosCompatClient()
const t = (key: string, params: Record<string, unknown>): string => i18n.global.t(key, params)

/** The backend's `detail` from the axios-shaped rejection of `slmApiCompat`, else the error's own message. */
export function extractErrorMessage(e: unknown, fallback: string): string {
  const detail = (e as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  if (typeof detail === 'string' && detail.length > 0) {
    return detail
  }
  return e instanceof Error ? e.message : fallback
}

const refusedText = (target: string): string => t('orchestrationView.actionFailed', { target })

const failedServices = (names: string[], total: number): string =>
  t('orchestrationView.servicesFailed', { count: names.length, total, names: names.join(', ') })

/** One service, on one node. */
function serviceRefusal(data: ServiceActionResponse, name: string): string | null {
  return data.success ? null : data.message || refusedText(name)
}

/** One service on every node that has it: `diagnostics` is keyed by the nodes that failed. */
function fleetRefusal(
  data: ServiceActionResponse & { diagnostics?: Record<string, string> | null },
  name: string
): string | null {
  if (data.success) return null
  const message = data.message || refusedText(name)
  const nodes = Object.keys(data.diagnostics ?? {})
  if (!nodes.length) return message
  return t('orchestrationView.failedOnNodes', { message, names: nodes.join(', ') })
}

/** start-all, stop-all and restart-all carry no `success` field. */
function bulkRefusal(data: BulkActionResponse): string | null {
  if (!data.failure_count) return null
  const names = Object.entries(data.results ?? {})
    .filter(([, result]) => !result.success)
    .map(([name]) => name)
  return failedServices(names, data.success_count + data.failure_count)
}

/** Every service of one node. */
function nodeRefusal(data: RestartAllServicesResponse, nodeId: string): string | null {
  if (data.success) return null
  // Typed here: on the response type's own intersection, `map` would give `unknown[]`.
  const results: RestartServiceResult[] = data.results ?? []
  const names = results.filter((r) => !r.success).map((r) => r.service_name)
  return names.length
    ? failedServices(names, data.total_services)
    : data.message || refusedText(nodeId)
}

function useActionRunner() {
  const actionError = ref<string | null>(null)

  /** Send one action. Resolves to the answer, refused or not, or null when the request failed. */
  async function run<T>(
    target: string,
    request: () => Promise<{ data: T }>,
    refusal: (data: T) => string | null = () => null
  ): Promise<T | null> {
    actionError.value = null
    try {
      const { data } = await request()
      const refused = refusal(data)
      if (refused) {
        actionError.value = refused
        logger.error(`Action on ${target} refused:`, refused)
      } else {
        logger.info(`Action on ${target} done`)
      }
      return data
    } catch (e) {
      actionError.value = extractErrorMessage(e, refusedText(target))
      logger.error(`Action on ${target} failed:`, e)
      return null
    }
  }

  return { actionError, run }
}

type Run = ReturnType<typeof useActionRunner>['run']

// Each caller writes its own literal path: the API contract guard reads the route from it (#22613).
function serviceActions(run: Run) {
  const serviceAction = (name: string, send: () => Promise<{ data: ServiceActionResponse }>) =>
    run(name, send, (data) => serviceRefusal(data, name))

  return {
    startService: (name: string, options?: ServiceActionRequest) =>
      serviceAction(name, () =>
        client.post<ServiceActionResponse>(`/orchestration/services/${name}/start`, options || {})
      ),
    stopService: (name: string, options?: ServiceActionRequest) =>
      serviceAction(name, () =>
        client.post<ServiceActionResponse>(`/orchestration/services/${name}/stop`, options || {})
      ),
    restartService: (name: string, options?: ServiceActionRequest) =>
      serviceAction(name, () =>
        client.post<ServiceActionResponse>(`/orchestration/services/${name}/restart`, options || {})
      ),
    migrateService: (name: string, request: ServiceMigrateRequest) =>
      serviceAction(name, () =>
        client.post<ServiceActionResponse>(`/orchestration/services/${name}/migrate`, request)
      ),
  }
}

function fleetActions(run: Run) {
  const fleetAction = (name: string, send: () => Promise<{ data: ServiceActionResponse }>) =>
    run(name, send, (data) => fleetRefusal(data, name))

  async function updateServiceCategory(name: string, category: 'autobot' | 'system'): Promise<boolean> {
    const body = { category } as ServiceCategoryUpdate
    return (await run(name, () => client.patch(`/fleet/services/${name}/category`, body))) !== null
  }

  return {
    startFleetService: (name: string) =>
      fleetAction(name, () => client.post<ServiceActionResponse>(`/fleet/services/${name}/start`)),
    stopFleetService: (name: string) =>
      fleetAction(name, () => client.post<ServiceActionResponse>(`/fleet/services/${name}/stop`)),
    restartFleetService: (name: string) =>
      fleetAction(name, () => client.post<ServiceActionResponse>(`/fleet/services/${name}/restart`)),
    updateServiceCategory,
  }
}

function bulkActions(run: Run, loading: Ref<boolean>, reloadStatus: () => Promise<unknown>) {
  async function bulkAction(
    send: () => Promise<{ data: BulkActionResponse }>
  ): Promise<BulkActionResponse | null> {
    loading.value = true
    try {
      const data = await run(
        i18n.global.t('orchestrationView.allServices'),
        send,
        bulkRefusal
      )
      if (data) await reloadStatus()
      return data
    } finally {
      loading.value = false
    }
  }

  // Restart All Services on a Node (Issue #725 parity — #15224)
  function restartAllNodeServices(nodeId: string, options?: RestartAllServicesRequest) {
    const url = `/nodes/${nodeId}/services/restart-all`
    return run(
      nodeId,
      () => client.post<RestartAllServicesResponse>(url, options || {}),
      (data) => nodeRefusal(data, nodeId)
    )
  }

  return {
    startAllServices: (options?: BulkActionRequest) =>
      bulkAction(() => client.post<BulkActionResponse>('/orchestration/start-all', options || {})),
    stopAllServices: (options?: BulkActionRequest) =>
      bulkAction(() => client.post<BulkActionResponse>('/orchestration/stop-all', options || {})),
    restartAllServices: (options?: BulkActionRequest) =>
      bulkAction(() => client.post<BulkActionResponse>('/orchestration/restart-all', options || {})),
    restartAllNodeServices,
  }
}

export function useOrchestrationActions(loading: Ref<boolean>, reloadStatus: () => Promise<unknown>) {
  const { actionError, run } = useActionRunner()
  return {
    actionError,
    ...serviceActions(run),
    ...fleetActions(run),
    ...bulkActions(run, loading, reloadStatus),
  }
}
