// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * useKnowledgeCleanupStats Composable
 *
 * Encapsulates all HTTP calls for CleanupStatistics:
 *   - scanForIssues  — POST /knowledge-maintenance/cleanup (dry_run=true)
 *   - runCleanup     — POST /knowledge-maintenance/cleanup (dry_run=false): asks for approval (#21383)
 *
 * Extracted from CleanupStatistics.vue (#6051).
 */

import { ref, readonly, type Ref } from 'vue'
import {
  postKnowledgeCleanup,
  requestKnowledgeCleanup,
  type CleanupOptions,
  type MaintenanceOutcome,
} from '@/utils/maintenanceProposal'
import { useLoadingState } from '@/composables/useLoadingState'

// ==================== Types ====================

export type { CleanupOptions }

export interface IssuesFound {
  empty_facts: number
  orphaned_tags: number
  malformed_metadata: number
}

export interface ScanResult {
  dry_run: boolean
  issues_found: IssuesFound
}

// ==================== Composable ====================

export interface UseKnowledgeCleanupStatsReturn {
  scanResult: Readonly<Ref<ScanResult | null>>
  isScanning: Readonly<Ref<boolean>>
  isCleaning: Readonly<Ref<boolean>>
  scanForIssues: (options: CleanupOptions) => Promise<ScanResult>
  runCleanup: (options: CleanupOptions) => Promise<MaintenanceOutcome>
}

export function useKnowledgeCleanupStats(): UseKnowledgeCleanupStatsReturn {
  const scanResult = ref<ScanResult | null>(null)

  const scanState = useLoadingState()
  const cleanState = useLoadingState()

  // Pattern B: POST mutation — dry-run scan for issues
  const scanForIssues = (options: CleanupOptions): Promise<ScanResult> =>
    scanState.wrap(async () => {
      const data = await postKnowledgeCleanup(options, true)
      // A scan that failed answers 200 with `status: error`; it must not read as "no issues".
      if (data.status === 'error') throw new Error(data.message ?? '')
      const found: unknown = data.issues_found
      const result: ScanResult = {
        dry_run: true,
        issues_found: (found as IssuesFound | null | undefined) ?? {
          empty_facts: 0,
          orphaned_tags: 0,
          malformed_metadata: 0,
        },
      }
      scanResult.value = result
      return result
    })

  // Ask for approval; nothing changes until a person approves it (#21383), so the scan stays as it is
  const runCleanup = (options: CleanupOptions): Promise<MaintenanceOutcome> =>
    cleanState.wrap(() => requestKnowledgeCleanup(options))

  return {
    scanResult: readonly(scanResult) as Readonly<Ref<ScanResult | null>>,
    isScanning: readonly(scanState.isLoading),
    isCleaning: readonly(cleanState.isLoading),
    scanForIssues,
    runCleanup,
  }
}

export default useKnowledgeCleanupStats
