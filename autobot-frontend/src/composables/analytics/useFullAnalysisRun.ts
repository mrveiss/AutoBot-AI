// Copyright 2025-2027 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { ref } from 'vue'
import type { ScanDefinition, ScanRunnerReturn } from '@/composables/useAnalyticsScanRunner'
import type { PatternAnalysisReport } from '@/composables/usePatternAnalysis'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useFullAnalysisRun')

interface PatternAnalysisComponent {
  runAnalysis: () => Promise<void>
  loadCachedData: () => Promise<boolean>
  error?: string
}

interface FullAnalysisDeps {
  scanRunner: ScanRunnerReturn
  indexCodebase: () => Promise<unknown>
  runCrossLanguageAnalysis: () => Promise<unknown>
  reportScanRun: (runner: ScanRunnerReturn) => void
  notify: (message: string, type?: 'success' | 'error') => void
  t: (key: string, params?: Record<string, unknown>) => string
}

/** What the page says when the pattern panel finishes or fails. */
function patternPanelEvents({ notify, t }: Pick<FullAnalysisDeps, 'notify' | 't'>) {
  const onPatternAnalysisComplete = (report: PatternAnalysisReport): void => {
    logger.info('Pattern analysis complete:', report?.analysis_summary)
    const count = report?.analysis_summary?.total_patterns_found || 0
    notify(t('analytics.codebase.notify.patternAnalysisComplete', { count }), 'success')
  }

  const onPatternAnalysisError = (message: string): void => {
    logger.error('Pattern analysis error:', message)
    notify(t('analytics.codebase.notify.patternAnalysisError', { error: message }), 'error')
  }

  return { onPatternAnalysisComplete, onPatternAnalysisError }
}

/**
 * The page's "run full analysis" and the events of its pattern analysis panel (Issue #208).
 *
 * Moved out of `CodebaseAnalytics.vue` (that file is at its size ceiling).
 */
export function useFullAnalysisRun(deps: FullAnalysisDeps) {
  const { scanRunner, t } = deps
  const patternAnalysisRef = ref<PatternAnalysisComponent | null>(null)

  const runPatterns = async (): Promise<void> => {
    const panel = patternAnalysisRef.value
    if (!panel?.runAnalysis) throw new Error('Component not ready')
    await panel.runAnalysis()
    if (patternAnalysisRef.value?.error) throw new Error(patternAnalysisRef.value.error)
  }

  const scans = (): ScanDefinition[] => [
    { id: 'indexing', label: t('analytics.codebase.scans.indexing'), run: async () => { await deps.indexCodebase() } },
    { id: 'patterns', label: t('analytics.codebase.scans.patterns'), run: runPatterns },
  ]

  const runFullAnalysis = async (): Promise<void> => {
    await scanRunner.runAll(scans())
    // A background task, so not a counted step: the panel shows how it ends. Not started after Stop.
    if (!scanRunner.cancelled.value) void deps.runCrossLanguageAnalysis()
    deps.reportScanRun(scanRunner)
    if (scanRunner.failedCount.value > 0) {
      const failed = scanRunner.results.value.filter((r) => r.status === 'failed')
      logger.warn(`Full analysis partial failure: ${failed.map((r) => r.label).join(', ')}`)
    }
  }

  return { patternAnalysisRef, runFullAnalysis, ...patternPanelEvents(deps) }
}
