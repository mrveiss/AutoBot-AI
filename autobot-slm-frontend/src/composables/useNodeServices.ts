// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Node Services Composable
 *
 * Service management operations for a specific node.
 * Used by NodeServicesPanel and FleetToolsTab Log Viewer.
 *
 * Issue #737 Phase 2: Shared composables
 */

import { ref, computed, toValue, type MaybeRef } from 'vue'
import i18n from '@/i18n'
import { useSlmApi } from './useSlmApi'
import type { ServiceActionResponse, ServiceLogsResponse } from '@/types/slm'
import { SERVICE_LOG_DEFAULT_LINES } from '@/constants/monitoring'

export interface Service {
  name: string
  status: 'running' | 'stopped' | 'failed' | 'unknown'
  pid?: number
  memory_mb?: number
  cpu_percent?: number
  uptime?: string
  category?: 'autobot' | 'system'
}

export function useNodeServices(nodeId: MaybeRef<string>) {
  const api = useSlmApi()

  const services = ref<Service[]>([])
  const isLoading = ref(false)
  const error = ref<string | null>(null)

  const resolvedNodeId = computed(() => toValue(nodeId))

  /**
   * Fetch all services for the node.
   */
  async function fetchServices(): Promise<Service[]> {
    if (!resolvedNodeId.value) {
      error.value = i18n.global.t('tools.nodeServices.noNodeSelected')
      return []
    }

    isLoading.value = true
    error.value = null

    try {
      const response = await api.getNodeServices(resolvedNodeId.value)
      services.value = response.services.map(s => ({
        name: s.service_name,
        status: s.status as Service['status'],
        pid: s.main_pid ?? undefined,
        // #13138: `memory_bytes` is optional AND nullable in the contract.
        memory_mb: s.memory_bytes != null ? s.memory_bytes / 1024 / 1024 : undefined,
        category: s.category,
      }))
      return services.value
    } catch (err) {
      error.value = err instanceof Error ? err.message : i18n.global.t('tools.nodeServices.fetchServicesFailed')
      return []
    } finally {
      isLoading.value = false
    }
  }

  /**
   * Start a service on the node.
   */
  async function startService(serviceName: string): Promise<ServiceActionResponse> {
    isLoading.value = true
    error.value = null

    try {
      const result = await api.startService(resolvedNodeId.value, serviceName)
      await fetchServices()
      return result
    } catch (err) {
      error.value = err instanceof Error ? err.message : i18n.global.t('tools.nodeServices.startServiceFailed')
      throw err
    } finally {
      isLoading.value = false
    }
  }

  /**
   * Stop a service on the node.
   */
  async function stopService(serviceName: string): Promise<ServiceActionResponse> {
    isLoading.value = true
    error.value = null

    try {
      const result = await api.stopService(resolvedNodeId.value, serviceName)
      await fetchServices()
      return result
    } catch (err) {
      error.value = err instanceof Error ? err.message : i18n.global.t('tools.nodeServices.stopServiceFailed')
      throw err
    } finally {
      isLoading.value = false
    }
  }

  /**
   * Restart a service on the node.
   */
  async function restartService(serviceName: string): Promise<ServiceActionResponse> {
    isLoading.value = true
    error.value = null

    try {
      const result = await api.restartService(resolvedNodeId.value, serviceName)
      await fetchServices()
      return result
    } catch (err) {
      error.value = err instanceof Error ? err.message : i18n.global.t('tools.nodeServices.restartServiceFailed')
      throw err
    } finally {
      isLoading.value = false
    }
  }

  /**
   * Get logs for a service.
   */
  async function getLogs(serviceName: string, lines = SERVICE_LOG_DEFAULT_LINES): Promise<string> {
    try {
      const response: ServiceLogsResponse = await api.getServiceLogs(
        resolvedNodeId.value,
        serviceName,
        { lines }
      )
      return response.logs || ''
    } catch (err) {
      error.value = err instanceof Error ? err.message : i18n.global.t('tools.nodeServices.fetchLogsFailed')
      // #15620: a failure must not resolve to the same value an empty journal
      // does. Callers render a falsy result as "No logs available", so
      // returning '' here turned a 504 -- a fetch cut short by its own ceiling
      // -- into "this node logged nothing". Rethrow, as the siblings above do.
      throw err
    }
  }

  /**
   * Get a specific service by name.
   */
  function getService(name: string): Service | undefined {
    return services.value.find(s => s.name === name)
  }

  /**
   * Check if a service is running.
   */
  function isServiceRunning(name: string): boolean {
    const service = getService(name)
    return service?.status === 'running'
  }

  return {
    services,
    isLoading,
    error,
    fetchServices,
    startService,
    stopService,
    restartService,
    getLogs,
    getService,
    isServiceRunning,
  }
}
