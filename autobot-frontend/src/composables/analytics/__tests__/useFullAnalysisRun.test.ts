// Copyright 2025-2027 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * The full analysis run starts the cross-language task apart from its counted
 * scans (#22612), and does not start it after Stop.
 */
import { describe, it, expect, vi } from 'vitest'

import { useAnalyticsScanRunner } from '@/composables/useAnalyticsScanRunner'
import { useFullAnalysisRun } from '../useFullAnalysisRun'

vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ info: vi.fn(), warn: vi.fn(), error: vi.fn(), debug: vi.fn() }),
}))

function setup(indexing: (cancel: () => void) => void = () => {}) {
  const scanRunner = useAnalyticsScanRunner()
  // Never settles: the run must not wait for the background task.
  const runCrossLanguageAnalysis = vi.fn(() => new Promise<void>(() => {}))
  const reportScanRun = vi.fn()
  const run = useFullAnalysisRun({
    scanRunner,
    indexCodebase: async () => indexing(scanRunner.cancel),
    runCrossLanguageAnalysis,
    reportScanRun,
    notify: vi.fn(),
    t: (key: string) => key,
  })
  run.patternAnalysisRef.value = { runAnalysis: async () => {}, loadCachedData: async () => true }
  return { scanRunner, runCrossLanguageAnalysis, reportScanRun, ...run }
}

describe('useFullAnalysisRun', () => {
  it('starts the cross-language task apart from the counted scans', async () => {
    const { scanRunner, runCrossLanguageAnalysis, reportScanRun, runFullAnalysis } = setup()

    await runFullAnalysis()

    expect(scanRunner.results.value.map((r) => r.id)).toEqual(['indexing', 'patterns'])
    expect(runCrossLanguageAnalysis).toHaveBeenCalledTimes(1)
    expect(reportScanRun).toHaveBeenCalledTimes(1)
  })

  it('does not start it after Stop', async () => {
    const { runCrossLanguageAnalysis, runFullAnalysis } = setup((cancel) => cancel())

    await runFullAnalysis()

    expect(runCrossLanguageAnalysis).not.toHaveBeenCalled()
  })
})
