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
