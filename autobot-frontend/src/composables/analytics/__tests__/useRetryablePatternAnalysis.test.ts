// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** #24631: Retry repeats the pattern operation that failed; dismissing clears the failure only. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { ref } from 'vue'

const error = ref<string | null>(null)
const wasInterrupted = ref(false)
const op = () => vi.fn(async () => {})
const patterns = {
  error,
  wasInterrupted,
  analysisReport: ref({ files: 1 }),
  loadCachedData: op(),
  getSummary: op(),
  getDuplicates: op(),
  getRegexOpportunities: op(),
  getComplexityHotspots: op(),
  getRefactoringSuggestions: op(),
}
vi.mock('@/composables/usePatternAnalysis', () => ({ usePatternAnalysis: () => patterns }))

import { useRetryablePatternAnalysis } from '../useRetryablePatternAnalysis'

const failOnce = (mock: ReturnType<typeof op>) =>
  mock.mockImplementationOnce(async () => { error.value = 'boom' })

describe('useRetryablePatternAnalysis (#24631)', () => {
  beforeEach(() => { error.value = null; vi.clearAllMocks() })

  it('retries the read that failed, with its arguments', async () => {
    const retryable = useRetryablePatternAnalysis((u) => u)
    failOnce(patterns.getDuplicates)
    await retryable.getDuplicates('sub')
    await retryable.retryFailed()
    expect(patterns.getDuplicates).toHaveBeenLastCalledWith('sub')
    expect(patterns.getDuplicates).toHaveBeenCalledTimes(2)
    expect(patterns.loadCachedData).not.toHaveBeenCalled()
  })

  it('retries a run the caller wraps', async () => {
    const retryable = useRetryablePatternAnalysis((u) => u)
    const run = op()
    failOnce(run)
    await retryable.retryable(run)()
    await retryable.retryFailed()
    expect(run).toHaveBeenCalledTimes(2)
  })

  it('dismisses the failure and leaves the results', () => {
    const retryable = useRetryablePatternAnalysis((u) => u)
    error.value = 'boom'
    wasInterrupted.value = true
    retryable.dismissError()
    expect(error.value).toBeNull()
    expect(wasInterrupted.value).toBe(false)
    expect(patterns.analysisReport.value).toEqual({ files: 1 })
  })
})
