// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The state owner sets outcome text and state together, and any other text resets it (#23115).
 */
import { describe, it, expect } from 'vitest'
import { ref } from 'vue'
import { useAnalyticsProgressState } from '../useAnalyticsProgressState'

const setup = () => {
  const progressStatus = ref('')
  return { progressStatus, ...useAnalyticsProgressState(progressStatus, (key) => key) }
}

describe('useAnalyticsProgressState.reportStatus', () => {
  it.each(['indexingCompleted', 'indexingFailed', 'indexingCancelled'] as const)(
    'sets the text and the %s state together, whatever the text says',
    (state) => {
      const { progressStatus, progressState, reportStatus } = setup()
      reportStatus('neutral words', state)
      expect(progressStatus.value).toBe('neutral words')
      expect(progressState.value).toBe(state)
    },
  )

  it('any later plain status text resets the state to idle', () => {
    const { progressStatus, progressState, reportStatus } = setup()
    reportStatus('done', 'indexingCompleted')
    progressStatus.value = 'Indexing...'
    expect(progressState.value).toBe('idle')
  })
})

describe('useAnalyticsProgressState panel reporters', () => {
  const runner = (failed: number, completed: number, total: number) =>
    ({ failedCount: ref(failed), completedCount: ref(completed), totalCount: ref(total) })

  it('reportPanelLoads with no failed scan reports panelsLoaded', () => {
    const { progressStatus, progressState, reportPanelLoads } = setup()
    reportPanelLoads(runner(0, 12, 12))
    expect(progressStatus.value).toBe('analytics.codebase.status.panelsLoaded')
    expect(progressState.value).toBe('panelsLoaded')
  })

  it('reportPanelLoads with a failed scan reports panelsPartial', () => {
    const { progressStatus, progressState, reportPanelLoads } = setup()
    reportPanelLoads(runner(3, 9, 12))
    expect(progressStatus.value).toBe('analytics.codebase.status.loadPartialFailed')
    expect(progressState.value).toBe('panelsPartial')
  })

  it('reportPanelLoads with fewer loaded than total and no failure reports panelsPartial with the panelsLoaded text', () => {
    const { progressStatus, progressState, reportPanelLoads } = setup()
    reportPanelLoads(runner(0, 9, 12))
    expect(progressStatus.value).toBe('analytics.codebase.status.panelsLoaded')
    expect(progressState.value).toBe('panelsPartial')
  })

  it('reportScanRun on a cancelled run (succeeded < total, none failed) reports scansPartial, not scansCompleted', () => {
    const { progressStatus, progressState, reportScanRun } = setup()
    reportScanRun(runner(0, 2, 3))
    expect(progressStatus.value).toBe('analytics.codebase.status.analysisComplete')
    expect(progressState.value).toBe('scansPartial')
  })

  it('reportScanRun reports scansCompleted only when every scan completed', () => {
    const { progressState, reportScanRun } = setup()
    reportScanRun(runner(0, 3, 3))
    expect(progressState.value).toBe('scansCompleted')
  })

  it('reportPanelLoadFailed reports panelsFailed', () => {
    const { progressStatus, progressState, reportPanelLoadFailed } = setup()
    reportPanelLoadFailed('boom')
    expect(progressStatus.value).toBe('analytics.codebase.status.loadFailed')
    expect(progressState.value).toBe('panelsFailed')
  })
})
