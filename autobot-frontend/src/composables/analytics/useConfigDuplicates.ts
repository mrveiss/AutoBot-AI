// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Composable: useConfigDuplicates
 *
 * Configuration duplicate detection analysis.
 * Extracted from useSpecializedAnalysis (Issue #2372).
 * Migrated from useAnalyticsFetch to useFetchEndpoint (Issue #5208 POC).
 */

import { useFetchEndpoint } from '@/composables/api/useFetchEndpoint'
import type {
  UseCodeIntelAnalysisDeps,
  ConfigDuplicatesResult,
} from './codeIntelTypes'

interface ConfigDuplicatesRaw {
  status: string
  duplicates_found?: number
  duplicates?: ConfigDuplicatesResult['duplicates']
  report?: string
}

/** The result inside an answer of the route; the stored answer has the same shape (#20491). */
export const toConfigDuplicates = (r: ConfigDuplicatesRaw): ConfigDuplicatesResult | null =>
  r.status === 'success'
    ? { duplicates_found: r.duplicates_found ?? 0, duplicates: r.duplicates ?? [], report: r.report ?? '' }
    : null

export function useConfigDuplicates(deps: UseCodeIntelAnalysisDeps) {
  const { withSourceId } = deps

  const endpoint = useFetchEndpoint<ConfigDuplicatesRaw, ConfigDuplicatesResult>(
    {
      path: '/api/analytics/codebase/config-duplicates',
      scopeToSource: true,
      requireSource: true,
      pickData: toConfigDuplicates,
    },
    { withSourceId },
  )

  return {
    configDuplicatesAnalysis: endpoint.data,
    loadingConfigDuplicates: endpoint.loading,
    configDuplicatesError: endpoint.error,
    loadConfigDuplicates: endpoint.load,
  }
}
