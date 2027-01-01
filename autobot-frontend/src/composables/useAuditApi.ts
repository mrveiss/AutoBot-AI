// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * AutoBot - AI-Powered Automation Platform
 * Author: mrveiss
 *
 * Vue Composable for Audit Logging API
 * Issue #578 - Audit Logging Dashboard GUI Integration
 */

import { ref, computed } from 'vue'
import { useApiClient } from '@/plugins/api'
import { createLogger } from '@/utils/debugUtils'
import { showSubtleErrorNotification } from '@/utils/cacheManagement'
import { usePollingJob } from '@/composables/usePollingJob'
import { useLoadingState } from '@/composables/useLoadingState'
import { isoDateStamp } from '@/utils/formatHelpers'
import { saveTextFile } from '@autobot/ui'
import type {
  AuditEntry,
  AuditQueryParams,
  AuditDashboardResponse,
  AuditStatisticsResponse,
  AuditStatisticsParams,
  AuditStatistics,
  AuditCleanupRequest,
  AuditCleanupResponse,
  AuditOperationsResponse,
  AuditFilter,
  AuditResult
} from '@/types/audit'
import {
  DEFAULT_AUDIT_FILTER,
  auditResultKey,
  auditTimestampToDate,
  getDateRangeForFilter,
  isTerminalAuditResult,
  localInputToIso,
} from '@/types/audit'
import { getApiBase } from '@/config/ssot-config'
import appConfig from '@/config/AppConfig.js'
import type { components, operations } from '@/types/generated/api'

/** Query of `GET /admin/event-logs` and `GET /security/command-history` (source of truth: generated api.ts). */
export type EventLogQuery = NonNullable<operations['list_event_logs_api_admin_event_logs_get']['parameters']['query']>
export type CommandHistoryQuery = NonNullable<
  operations['get_command_history_api_security_command_history_get']['parameters']['query']
>

/** One compliance event as `GET /admin/event-logs` returns it (the audit store's event dict, untyped in the contract). */
export interface ComplianceEvent {
  id: string
  action: string
  actor_id: string
  occurred_at: number
  outcome: string
  resource_type?: string | null
}

/** The page `GET /admin/event-logs` returns (an untyped dict in the contract). */
export interface EventLogsPage {
  events: ComplianceEvent[]
  count: number
  limit: number
  offset: number
  available_event_types: string[]
}

/** One command-execution record in `command_history` of `GET /security/command-history` (a dict in the contract). */
export interface CommandHistoryEntry {
  timestamp: string
  user: string | null
  action: string
  outcome: string
  details: Record<string, unknown>
}

/** The state of the audit log's hash chain, one verification of it, and one fault it found (#22006). */
export type AuditChainStatus = components['schemas']['AuditIntegrityStatus']
export type AuditChainReport = components['schemas']['AuditIntegrityReport']
export type AuditChainFinding = components['schemas']['AuditIntegrityFinding']

const logger = createLogger('useAuditApi')

/** `params` as a query string with its `?`, leaving out what is unset; empty when nothing is set. */
function toQueryString(params: AuditQueryParams = {}): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value) search.append(key, String(value))
  }
  const query = search.toString()
  return query ? `?${query}` : ''
}

export function useAuditApi() {
  const api = useApiClient()

  return {
    async queryLogs(params?: AuditQueryParams): Promise<AuditDashboardResponse | null> {
      try {
        const url = `${getApiBase()}/audit/logs${toQueryString(params)}`
        return await api.get<AuditDashboardResponse>(url)
      } catch (error: unknown) {
        logger.error('Failed to load audit logs', error)
        showSubtleErrorNotification('Error', 'Failed to load audit logs', 'error')
        return { success: false, total_returned: 0, has_more: false, entries: [], query: {} }
      }
    },

    /** Compliance events, newest first; admin only (the backend is the gate). `null` when the call fails. */
    async queryEventLogs(params: EventLogQuery = {}): Promise<EventLogsPage | null> {
      try {
        return (await api.call('get', '/api/admin/event-logs', { query: params })) as unknown as EventLogsPage
      } catch (error: unknown) {
        logger.error('Failed to load event logs', error)
        return null
      }
    },

    /** Command execution history from the audit trail; admin only. `null` when the call fails. */
    async getCommandHistory(params: CommandHistoryQuery = {}): Promise<CommandHistoryEntry[] | null> {
      try {
        const reply = await api.call('get', '/api/security/command-history', { query: params })
        return reply.command_history as unknown as CommandHistoryEntry[]
      } catch (error: unknown) {
        logger.error('Failed to load command history', error)
        return null
      }
    },

    /** The last verification of the audit chain and its newest entry; admin only. `null` when the call fails. */
    async getChainStatus(): Promise<AuditChainStatus | null> {
      try {
        return await api.call('get', '/api/audit/integrity')
      } catch (error: unknown) {
        logger.error('Failed to load the audit chain status', error)
        return null
      }
    },

    /** Verify the whole audit chain now; a human admin only. Throws, so the caller can say why it was refused. */
    async verifyChain(): Promise<AuditChainReport> {
      return await api.call('post', '/api/audit/integrity/verify', { timeout: appConfig.getTimeout('long') })
    },

    async getStatistics(params?: AuditStatisticsParams): Promise<AuditStatisticsResponse | null> {
      try {
        return await api.get<AuditStatisticsResponse>(`${getApiBase()}/audit/statistics${toQueryString(params)}`)
      } catch (error: unknown) {
        logger.error('Failed to load audit statistics', error)
        showSubtleErrorNotification('Error', 'Failed to load audit statistics', 'error')
        return null
      }
    },

    async getSessionAuditTrail(sessionId: string): Promise<AuditDashboardResponse | null> {
      try {
        return await api.get<AuditDashboardResponse>(`${getApiBase()}/audit/session/${sessionId}`)
      } catch (error: unknown) {
        logger.error('Failed to load session audit trail', error)
        showSubtleErrorNotification('Error', 'Failed to load session audit trail', 'error')
        return null
      }
    },

    async getUserAuditTrail(userId: string, days: number = 7): Promise<AuditDashboardResponse | null> {
      try {
        return await api.get<AuditDashboardResponse>(`${getApiBase()}/audit/user/${userId}?days=${days}`)
      } catch (error: unknown) {
        logger.error('Failed to load user audit trail', error)
        showSubtleErrorNotification('Error', 'Failed to load user audit trail', 'error')
        return null
      }
    },

    async getFailedOperations(hours: number = 24, resultFilter: AuditResult = 'denied'): Promise<AuditDashboardResponse | null> {
      try {
        return await api.get<AuditDashboardResponse>(
          `${getApiBase()}/audit/failures?hours=${hours}&result_filter=${resultFilter}`
        )
      } catch (error: unknown) {
        logger.error('Failed to load failed operations', error)
        showSubtleErrorNotification('Error', 'Failed to load failed operations', 'error')
        return null
      }
    },

    async cleanupLogs(request: AuditCleanupRequest): Promise<AuditCleanupResponse | null> {
      try {
        return await api.post<AuditCleanupResponse>(`${getApiBase()}/audit/cleanup`, request)
      } catch (error: unknown) {
        logger.error('Failed to cleanup audit logs', error)
        showSubtleErrorNotification('Error', 'Failed to cleanup audit logs', 'error')
        return null
      }
    },

    async getOperationTypes(): Promise<AuditOperationsResponse | null> {
      try {
        return await api.get<AuditOperationsResponse>(`${getApiBase()}/audit/operations`)
      } catch (error: unknown) {
        logger.error('Failed to load operation types', error)
        showSubtleErrorNotification('Error', 'Failed to load operation types', 'error')
        return { success: false, categories: {}, total_operations: 0 }
      }
    }
  }
}

export function useAuditState() {
  const auditApi = useAuditApi()

  const entries = ref<AuditEntry[]>([])
  // The server's count over the whole log for the current filters; null until read, and after a failed read.
  const statistics = ref<AuditStatistics | null>(null)
  // Failed Operations rows live apart from `entries`, which is the Audit Logs tab's page.
  const failureEntries = ref<AuditEntry[]>([])
  // True when the last statistics request failed.
  const statisticsFailed = ref(false)
  const vmInfo = ref<{ vm_source: string; vm_name: string } | null>(null)
  const operationCategories = ref<Record<string, string[]>>({})
  const totalOperations = ref(0)
  const { isLoading: loading, wrap } = useLoadingState()
  const { isLoading: loadingStats, wrap: wrapStats } = useLoadingState()
  const { isLoading: loadingTrail, wrap: wrapTrail } = useLoadingState()
  const error = ref<string | null>(null)
  const hasMore = ref(false)
  const totalReturned = ref(0)

  const filter = ref<AuditFilter>({ ...DEFAULT_AUDIT_FILTER })
  const currentPage = ref(1)
  const pageSize = ref(100)
  const isPolling = ref(false)
  // Bumped on every poll so panels that own their own rows (event logs, command history) reload too.
  const refreshTick = ref(0)
  const pollingIntervalMs = ref(30000)
  const selectedEntry = ref<AuditEntry | null>(null)
  const selectedSessionId = ref<string | null>(null)
  const selectedUserId = ref<string | null>(null)
  const sessionTrail = ref<AuditEntry[]>([])
  const userTrail = ref<AuditEntry[]>([])

  const successEntries = computed(() => entries.value.filter((e) => auditResultKey(e) === 'success'))
  // An `attempted` row has no outcome yet, so it is neither a success nor a failure (#20665).
  const terminalEntries = computed(() => entries.value.filter((e) => isTerminalAuditResult(auditResultKey(e))))
  const failedEntries = computed(() => terminalEntries.value.filter((e) => auditResultKey(e) !== 'success'))
  const deniedEntries = computed(() => entries.value.filter((e) => auditResultKey(e) === 'denied'))

  const uniqueOperations = computed(() => {
    const ops = new Set(entries.value.map((e) => e.operation))
    return Array.from(ops).sort()
  })

  const uniqueUsers = computed(() => {
    const users = new Set(entries.value.map((e) => e.user_id).filter(Boolean))
    return Array.from(users).sort() as string[]
  })

  /** The time range and filters shared by the list and its statistics. */
  function buildScopeParams(): AuditStatisticsParams {
    const params: AuditStatisticsParams = {}
    if (filter.value.dateRange === 'custom') {
      if (filter.value.startDate) params.start_time = localInputToIso(filter.value.startDate)
      if (filter.value.endDate) params.end_time = localInputToIso(filter.value.endDate)
    } else {
      const { start, end } = getDateRangeForFilter(filter.value.dateRange)
      params.start_time = start.toISOString()
      params.end_time = end.toISOString()
    }
    if (filter.value.operation) params.operation = filter.value.operation
    if (filter.value.userId) params.user_id = filter.value.userId
    if (filter.value.sessionId) params.session_id = filter.value.sessionId
    if (filter.value.vmName) params.vm_name = filter.value.vmName
    return params
  }

  function buildQueryParams(): AuditQueryParams {
    const params: AuditQueryParams = {
      ...buildScopeParams(),
      limit: filter.value.limit,
      offset: (currentPage.value - 1) * pageSize.value
    }
    if (filter.value.result) params.result = filter.value.result
    return params
  }

  // As for the statistics below: a slower answer for an earlier filter must not replace the current one.
  let logsRequest = 0

  async function loadLogs() {
    const request = ++logsRequest
    error.value = null
    await wrap(async () => {
      try {
        const params = buildQueryParams()
        const result = await auditApi.queryLogs(params)
        if (request !== logsRequest) return
        if (result && result.success) {
          entries.value = result.entries
          hasMore.value = result.has_more
          totalReturned.value = result.total_returned
        }
      } catch (e) {
        error.value = e instanceof Error ? e.message : 'Unknown error'
        logger.error('Failed to load audit logs:', e)
      }
    })
  }

  // A slower answer for an earlier filter must not replace the answer for the current one.
  let statisticsRequest = 0

  async function loadStatistics() {
    const request = ++statisticsRequest
    statisticsFailed.value = false
    await wrapStats(async () => {
      let result: AuditStatisticsResponse | null = null
      try {
        result = await auditApi.getStatistics(buildScopeParams())
      } catch (e) {
        logger.error('Failed to load audit statistics:', e)
      }
      if (request !== statisticsRequest) return
      statisticsFailed.value = !result?.success // getStatistics resolves null when the request failed
      statistics.value = result?.success ? result.statistics : null
      if (result?.success) vmInfo.value = result.vm_info
    })
  }

  /** The list and its statistics, which follow the same filters. */
  async function reload() {
    await Promise.all([loadLogs(), loadStatistics()])
  }

  async function loadOperationCategories() {
    try {
      const result = await auditApi.getOperationTypes()
      if (result && result.success) {
        operationCategories.value = result.categories
        totalOperations.value = result.total_operations
      }
    } catch (e) {
      logger.error('Failed to load operation categories:', e)
    }
  }

  async function loadSessionTrail(sessionId: string) {
    selectedSessionId.value = sessionId
    await wrapTrail(async () => {
      try {
        const result = await auditApi.getSessionAuditTrail(sessionId)
        if (result && result.success) {
          sessionTrail.value = result.entries
        }
      } catch (e) {
        logger.error('Failed to load session trail:', e)
      }
    })
  }

  async function loadUserTrail(userId: string, days: number = 7) {
    selectedUserId.value = userId
    await wrapTrail(async () => {
      try {
        const result = await auditApi.getUserAuditTrail(userId, days)
        if (result && result.success) {
          userTrail.value = result.entries
        }
      } catch (e) {
        logger.error('Failed to load user trail:', e)
      }
    })
  }

  async function loadFailedOperations(hours: number = 24) {
    await wrap(async () => {
      try {
        const result = await auditApi.getFailedOperations(hours)
        if (result && result.success) {
          failureEntries.value = result.entries
        }
      } catch (e) {
        logger.error('Failed to load failed operations:', e)
      }
    })
  }

  async function cleanupLogs(daysToKeep: number, confirm: boolean = false) {
    if (!confirm) {
      return { success: false, message: 'Confirmation required' }
    }
    try {
      const result = await auditApi.cleanupLogs({ days_to_keep: daysToKeep, confirm: true })
      if (result && result.success) {
        await loadLogs()
        await loadStatistics()
      }
      return result
    } catch (e) {
      logger.error('Failed to cleanup logs:', e)
      return { success: false, message: 'Cleanup failed' }
    }
  }

  async function setFilter(newFilter: Partial<AuditFilter>) {
    filter.value = { ...filter.value, ...newFilter }
    currentPage.value = 1
    await reload()
  }

  async function resetFilter() {
    filter.value = { ...DEFAULT_AUDIT_FILTER }
    currentPage.value = 1
    await reload()
  }

  async function nextPage() {
    if (hasMore.value) {
      currentPage.value++
      await loadLogs()
    }
  }

  async function prevPage() {
    if (currentPage.value > 1) {
      currentPage.value--
      await loadLogs()
    }
  }

  function selectEntry(entry: AuditEntry | null) {
    selectedEntry.value = entry
  }

  let _stopAuditPoller: (() => void) | null = null

  function startPolling(intervalMs = 30000) {
    if (_stopAuditPoller) _stopAuditPoller()
    pollingIntervalMs.value = intervalMs
    isPolling.value = true
    logger.debug(`Started polling every ${intervalMs}ms`)
    const poller = usePollingJob<void>(
      async () => {
        logger.debug('Polling for audit log updates...')
        await loadLogs()
        await loadStatistics()
        refreshTick.value++
      },
      { intervalMs }
    )
    _stopAuditPoller = poller.stop
    poller.start('')
  }

  function stopPolling() {
    if (_stopAuditPoller) _stopAuditPoller()
    _stopAuditPoller = null
    isPolling.value = false
    logger.debug('Stopped polling')
  }

  async function initialize() {
    await Promise.all([loadLogs(), loadStatistics(), loadOperationCategories()])
  }

  function exportToJson(): string {
    return JSON.stringify(entries.value, null, 2)
  }

  function escapeCsvField(field: string | null | undefined): string {
    if (!field) return '""'
    let escaped = field
    if (/^[=+\-@]/.test(escaped)) {
      escaped = "'" + escaped
    }
    if (/[",\n\r]/.test(escaped)) {
      return '"' + escaped.replace(/"/g, '""') + '"'
    }
    return escaped
  }

  function exportToCsv(): string {
    const headers = ['Timestamp', 'Operation', 'Result', 'User ID', 'User Name', 'Session ID', 'VM Name', 'IP Address']
    const rows = entries.value.map((entry) => [
      escapeCsvField(auditTimestampToDate(entry.timestamp).toISOString()),
      escapeCsvField(entry.operation),
      escapeCsvField(entry.result),
      escapeCsvField(entry.user_id),
      escapeCsvField(entry.user_name),
      escapeCsvField(entry.session_id),
      escapeCsvField(entry.vm_name),
      escapeCsvField(entry.ip_address)
    ])
    return [headers.join(','), ...rows.map((row) => row.join(','))].join('\n')
  }

  function downloadExport(format: 'json' | 'csv') {
    const content = format === 'json' ? exportToJson() : exportToCsv()
    const mimeType = format === 'json' ? 'application/json' : 'text/csv'
    const filename = `audit-logs-${isoDateStamp()}.${format}`
    saveTextFile(content, filename, mimeType)
  }

  // usePollingJob handles cleanup via its own onScopeDispose hook.

  return {
    entries, failureEntries, statistics, statisticsFailed, vmInfo, operationCategories, totalOperations,
    loading, loadingStats, error, hasMore, totalReturned,
    filter, currentPage, pageSize, isPolling, refreshTick, pollingIntervalMs,
    selectedEntry, selectedSessionId, selectedUserId, sessionTrail, userTrail, loadingTrail,
    successEntries, failedEntries, deniedEntries, uniqueOperations, uniqueUsers,
    loadLogs, reload, loadStatistics, loadOperationCategories, loadSessionTrail, loadUserTrail,
    loadFailedOperations, cleanupLogs, setFilter, resetFilter, nextPage, prevPage,
    selectEntry, startPolling, stopPolling, initialize, exportToJson, exportToCsv, downloadExport
  }
}
