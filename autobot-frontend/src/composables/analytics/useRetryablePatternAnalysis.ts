// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Composable: useRetryablePatternAnalysis (#24631)
 *
 * `usePatternAnalysis` with a Retry that repeats the load or run that failed, and a dismissal that
 * clears the failure and leaves the results.
 */

import { watch } from 'vue'
import { usePatternAnalysis } from '@/composables/usePatternAnalysis'

export function useRetryablePatternAnalysis(withSourceId: (url: string) => string) {
  const patterns = usePatternAnalysis(withSourceId)
  const { error, wasInterrupted } = patterns
  let failed: (() => Promise<unknown>) | null = null
  let claimed = false

  watch(error, (message) => { if (!message) claimed = false }, { flush: 'sync' })

  /** Remembers `operation` when it is the one that leaves a failure behind. */
  const retryable = <A extends unknown[], R>(operation: (...args: A) => Promise<R>) =>
    async (...args: A): Promise<R> => {
      const result = await operation(...args)
      if (error.value && !claimed) {
        claimed = true
        failed = () => operation(...args)
      }
      return result
    }

  const loadCachedData = retryable(patterns.loadCachedData)

  const retryFailed = () => {
    const again = failed ?? patterns.loadCachedData
    error.value = null
    return again()
  }

  const dismissError = () => {
    error.value = null
    wasInterrupted.value = false
  }

  return {
    ...patterns,
    loadCachedData,
    getSummary: retryable(patterns.getSummary),
    getDuplicates: retryable(patterns.getDuplicates),
    getRegexOpportunities: retryable(patterns.getRegexOpportunities),
    getComplexityHotspots: retryable(patterns.getComplexityHotspots),
    getRefactoringSuggestions: retryable(patterns.getRefactoringSuggestions),
    retryable,
    retryFailed,
    dismissError,
  }
}
