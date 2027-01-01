// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Developer Speedup Composable
 * Issue #902 - Developer Speedup Tools
 */

import { ref, onMounted, getCurrentInstance } from 'vue'
import { httpErrorText, isHttpError } from '@autobot/ui'
import i18n from '@/i18n'
import ApiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import { getApiBase } from '@/config/ssot-config'
import { useLoadingState } from './useLoadingState'

const logger = createLogger('useDevSpeedup')

/** A 403 is the admin gate (#22378): show the i18n message, not the raw HTTP error. */
function describeError(err: unknown, fallback: string): string {
  if (isHttpError(err) && err.status === 403) return i18n.global.t('views.devSpeedup.adminRequired')
  return err instanceof Error ? err.message : fallback
}

// ===== Type Definitions =====

export interface CodeTemplate {
  id: string
  name: string
  description: string
  language: string
  template: string
  variables: string[]
  category: string
}

export interface SpeedupAction {
  id: string
  action: string
  timestamp: string
  input: string
  output: string
}

/** GET /dev-speedup/status: the code-search index of ONE code source. */
export interface DevSpeedupStatus {
  status: string
  capabilities: { npu_acceleration: boolean }
  /** On a failed index read the route still answers 200, with `status: 'error'` here. */
  search_index: {
    total_files_indexed?: number
    languages?: Record<string, number>
    cache_keys?: number
    status?: string
    error?: string
  }
}

export interface UseDevSpeedupOptions {
  autoFetch?: boolean
}

// ===== Composable Implementation =====

export function useDevSpeedup(options: UseDevSpeedupOptions = {}) {
  const { autoFetch = false } = options

  // State
  const templates = ref<CodeTemplate[]>([])
  const actionHistory = ref<SpeedupAction[]>([])
  const { isLoading, wrap } = useLoadingState()
  const error = ref<string | null>(null)

  // ===== API Methods =====

  async function fetchTemplates(category?: string): Promise<void> {
    error.value = null
    return wrap(async () => {
      try {
        const params = category ? `?category=${category}` : ''
        const data = await ApiClient.get<{ templates: CodeTemplate[] }>(`${getApiBase()}/dev-speedup/templates${params}`)
        templates.value = data.templates || []
        logger.debug('Fetched templates:', templates.value.length)
      } catch (err) {
        const message = describeError(err, 'Failed to fetch templates')
        logger.error('Failed to fetch templates:', err)
        error.value = message
      }
    })
  }

  async function fetchHistory(): Promise<void> {
    try {
      const data = await ApiClient.get<{ actions: SpeedupAction[] }>(`${getApiBase()}/dev-speedup/history`)
      actionHistory.value = data.actions || []
      logger.debug('Fetched action history:', actionHistory.value.length)
    } catch (err) {
      const message = describeError(err, 'Failed to fetch history')
      logger.error('Failed to fetch history:', err)
      error.value = message
    }
  }

  const indexStatus = ref<DevSpeedupStatus | null>(null)
  const indexStatusError = ref<string | null>(null)
  const { isLoading: isStatusLoading, wrap: wrapStatus } = useLoadingState()

  function resetStatus(): void {
    indexStatus.value = null
    indexStatusError.value = null
  }

  async function fetchStatus(sourceId: string): Promise<void> {
    resetStatus()
    const failed = i18n.global.t('views.devSpeedup.status.failedFallback')
    return wrapStatus(async () => {
      try {
        const data = await ApiClient.get<DevSpeedupStatus>(`${getApiBase()}/dev-speedup/status?source_id=${encodeURIComponent(sourceId)}`)
        if (data.search_index.status === 'error') indexStatusError.value = data.search_index.error || failed
        else indexStatus.value = data
      } catch (err) {
        logger.error('Failed to fetch index status:', err)
        const forbidden = isHttpError(err) && err.status === 403
        indexStatusError.value = forbidden ? describeError(err, failed) : httpErrorText(err, failed)
      }
    })
  }

  // ===== Lifecycle =====

  if (getCurrentInstance()) {
    onMounted(() => {
      if (autoFetch) {
        Promise.all([fetchTemplates(), fetchHistory()])
      }
    })
  }

  return {
    // State
    templates,
    actionHistory,
    isLoading,
    error,
    indexStatus,
    indexStatusError,
    isStatusLoading,

    // Methods
    fetchTemplates,
    fetchHistory,
    fetchStatus,
    resetStatus,
  }
}

export default useDevSpeedup
