// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Sequential scan runner with per-scan status tracking (#1418).
 *
 * Executes an array of scan definitions one-by-one, tracking status,
 * timing, and errors for each. Provides reactive progress computed
 * properties for UI consumption.
 *
 * Usage:
 *   const runner = useAnalyticsScanRunner()
 *   await runner.runAll([
 *     { id: 'deps', label: 'Dependencies', run: () => loadDeps() },
 *     { id: 'sec',  label: 'Security',     run: () => loadSec() },
 *   ])
 *   // runner.results.value — per-scan status
 *   // runner.progress.value — 0-100
 *
 * Copyright (c) 2025 mrveiss
 * Author: mrveiss
 */

import { ref, computed, getCurrentScope, onScopeDispose, type Ref, type ComputedRef } from 'vue'
import { createLogger } from '@/utils/debugUtils'
import type { ApiResourceOutcome } from '@/composables/useApiResource'

const logger = createLogger('useAnalyticsScanRunner')

export type ScanStatus = 'pending' | 'running' | 'completed' | 'failed' | 'skipped'

export interface ScanDefinition {
  id: string
  label: string
  run: () => Promise<void>
  skip?: () => boolean
}

/** What the runner takes: a scan may also resolve how its load ended, and is then failed or skipped by it. */
export type RunnableScan = Omit<ScanDefinition, 'run'> & {
  run: () => Promise<ApiResourceOutcome | void>
}

export interface ScanResult {
  id: string
  label: string
  status: ScanStatus
  error?: string
  durationMs?: number
}

export interface ScanRunnerReturn {
  running: Ref<boolean>
  results: Ref<ScanResult[]>
  currentScanId: Ref<string | null>
  cancelled: Ref<boolean>
  completedCount: ComputedRef<number>
  failedCount: ComputedRef<number>
  skippedCount: ComputedRef<number>
  totalCount: ComputedRef<number>
  progress: ComputedRef<number>
  runAll: (scans: RunnableScan[]) => Promise<void>
  reset: () => void
  cancel: () => void
}

/** Record how a started scan ended; a load that was aborted did not complete (#23180). */
function settleScan(entry: ScanResult, start: number, outcome: ApiResourceOutcome | void): void {
  const elapsed = Math.round(performance.now() - start)
  entry.durationMs = elapsed
  if (!outcome || outcome.ok) {
    entry.status = 'completed'
    logger.info(`[${entry.id}] completed in ${elapsed}ms`)
  } else if (outcome.aborted) {
    entry.status = 'skipped'
    logger.info(`[${entry.id}] aborted after ${elapsed}ms`)
  } else {
    entry.status = 'failed'
    entry.error = outcome.error.message
    logger.error(`[${entry.id}] failed after ${elapsed}ms: ${entry.error}`)
  }
}

/** Execute a single scan, updating the result entry in-place. */
async function executeScan(
  scan: RunnableScan,
  results: Ref<ScanResult[]>,
  currentScanId: Ref<string | null>,
  index: number,
): Promise<void> {
  const entry = results.value[index]

  if (scan.skip?.()) {
    entry.status = 'skipped'
    entry.durationMs = 0
    logger.info(`[${scan.id}] skipped: ${scan.label}`)
    return
  }

  currentScanId.value = scan.id
  entry.status = 'running'
  const start = performance.now()
  logger.info(`[${scan.id}] started: ${scan.label}`)

  try {
    settleScan(entry, start, await scan.run())
  } catch (e: unknown) {
    const error = e instanceof Error ? e : new Error(String(e))
    settleScan(entry, start, { ok: false, aborted: false, error })
  }
}

/**
 * Composable for sequential analytics scan execution with
 * per-scan status tracking and reactive progress.
 */
export function useAnalyticsScanRunner(): ScanRunnerReturn {
  const running: Ref<boolean> = ref(false)
  const results: Ref<ScanResult[]> = ref([])
  const currentScanId: Ref<string | null> = ref(null)
  const cancelled: Ref<boolean> = ref(false)

  const completedCount = computed(
    () => results.value.filter((r) => r.status === 'completed').length,
  )
  const failedCount = computed(
    () => results.value.filter((r) => r.status === 'failed').length,
  )
  const skippedCount = computed(
    () => results.value.filter((r) => r.status === 'skipped').length,
  )
  const totalCount = computed(() => results.value.length)

  const progress = computed(() => {
    const total = totalCount.value
    if (total === 0) return 0
    const done = completedCount.value + failedCount.value + skippedCount.value
    return Math.round((done / total) * 100)
  })

  /**
   * Run all scans sequentially, updating results as each completes.
   *
   * @param scans  Array of scan definitions to execute in order.
   */
  const runAll = async (scans: RunnableScan[]): Promise<void> => {
    if (disposed) {
      logger.info('runAll refused: the owning scope is disposed')
      return
    }
    if (running.value) {
      logger.info('runAll already in progress, skipping')
      return
    }
    running.value = true
    cancelled.value = false
    results.value = scans.map((s) => ({
      id: s.id,
      label: s.label,
      status: 'pending' as ScanStatus,
    }))

    logger.info(`Starting ${scans.length} scans sequentially`)

    for (let i = 0; i < scans.length; i++) {
      if (cancelled.value) {
        for (let j = i; j < scans.length; j++) {
          results.value[j].status = 'skipped'
          results.value[j].durationMs = 0
        }
        logger.info('Scan runner cancelled, skipped remaining scans')
        break
      }
      await executeScan(scans[i], results, currentScanId, i)
    }

    const summary = [
      `completed=${completedCount.value}`,
      `failed=${failedCount.value}`,
      `skipped=${skippedCount.value}`,
    ].join(', ')
    logger.info(`All scans finished: ${summary}`)

    currentScanId.value = null
    running.value = false
  }

  /** Reset all state to initial values. */
  const reset = (): void => {
    running.value = false
    results.value = []
    currentScanId.value = null
    cancelled.value = false
  }

  const cancel = (): void => {
    cancelled.value = true
    logger.info('Scan runner cancellation requested')
  }

  // #21474: the runner ends with its owner. A page left mid-run (a source switch remounts it)
  // starts none of the remaining scans, and a disposed runner starts no new run.
  let disposed = false
  if (getCurrentScope()) {
    onScopeDispose(() => {
      disposed = true
      cancel()
    })
  }

  return {
    running,
    results,
    currentScanId,
    cancelled,
    completedCount,
    failedCount,
    skippedCount,
    totalCount,
    progress,
    runAll,
    reset,
    cancel,
  }
}

export default useAnalyticsScanRunner
