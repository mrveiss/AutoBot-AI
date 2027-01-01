// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Secrets Audit Log API Composable
 *
 * Issue #3988: Fetch real audit logs from backend instead of using hardcoded mock data
 *
 * Provides API access to security audit logs for secret operations.
 * Handles filtering by operation type, user, and date range. The server returns secret operations only
 * (`operation_group=secret`), so a page and its `has_more` count nothing else (#20173).
 */

import { ref } from 'vue'
import { useApiClient } from '@/plugins/api'
import { getApiBase } from '@/config/ssot-config'
import { createLogger } from '@/utils/debugUtils'
import { useLoadingState } from '@/composables/useLoadingState'
import type { AuditApiEntry, AuditDashboardResponse } from '@/types/audit'

const logger = createLogger('SecretsAuditApi')

export function useSecretsAuditApi() {
  const api = useApiClient()

  const { isLoading: loading, wrap } = useLoadingState()
  // True when the log could not be read, which is not the same as an empty log.
  const failed = ref(false)
  const entries = ref<AuditApiEntry[]>([])
  const hasMore = ref(false)
  const totalCount = ref(0)

  // A slower answer for an earlier filter must not replace the answer for the current one.
  let latestRequest = 0

  const fetchAuditLogs = async (options?: {
    operationFilter?: string
    userIdFilter?: string
    startTime?: string
    endTime?: string
    limit?: number
    offset?: number
  }) => {
    const request = ++latestRequest
    failed.value = false

    const params = new URLSearchParams({ operation_group: 'secret' })

    if (options?.operationFilter && options.operationFilter !== 'all') {
      // The backend writes `secret.<verb>` (api/secrets_audit.py SECRET_OPERATIONS)
      const backendOp = `secret.${options.operationFilter}`
      params.append('operation', backendOp)
    }

    if (options?.userIdFilter && options.userIdFilter !== 'all') {
      params.append('user_id', options.userIdFilter)
    }

    if (options?.startTime) params.append('start_time', options.startTime)
    if (options?.endTime) params.append('end_time', options.endTime)

    const limit = options?.limit ?? 100
    const offset = options?.offset ?? 0
    params.append('limit', String(limit))
    params.append('offset', String(offset))

    return wrap(async () => {
      try {
        const data = await api.get<AuditDashboardResponse<AuditApiEntry>>(
          `${getApiBase()}/audit/logs?${params.toString()}`
        )

        if (!data.success) {
          throw new Error('Failed to fetch audit logs')
        }
        if (request !== latestRequest) return null

        entries.value = data.entries
        hasMore.value = data.has_more
        totalCount.value = data.total_returned

        return data
      } catch (err: unknown) {
        logger.error('Failed to fetch audit logs', err)
        if (request !== latestRequest) return null
        clearCache()
        failed.value = true
        return null
      }
    })
  }

  const clearCache = () => {
    entries.value = []
    hasMore.value = false
    totalCount.value = 0
    failed.value = false
  }

  return {
    loading,
    failed,
    entries,
    hasMore,
    totalCount,
    fetchAuditLogs,
    clearCache
  }
}
