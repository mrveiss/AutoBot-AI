// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Composable: useCodeSmellAnalysis
 *
 * Code smell detection and health score calculation.
 * Extracted from useCodeIntelAnalysis (Issue #2260).
 * Routed through useFetchEndpoint<T> (Issue #5153 wave 2).
 *
 * Both backing endpoints analyse one registered source (#23164): they are
 * scoped with `requireSource`, and nothing is requested when none is selected.
 */

import { ref, computed } from 'vue'
import type {
  UseCodeIntelAnalysisDeps,
  CodeSmellsReportData,
  CodeHealthScoreData,
} from './codeIntelTypes'
import { useFetchEndpoint } from '@/composables/api/useFetchEndpoint'
import { runTimed } from '@/composables/api/useTimedNotify'
import { hasSourceIdInUrl } from '@/utils/sourceIdInUrl'

interface AnalyzeResponse {
  report?: CodeSmellsReportData
}

export function useCodeSmellAnalysis(deps: UseCodeIntelAnalysisDeps) {
  const { t, notify, withSourceId } = deps

  /** True when a source is selected; otherwise says so, and the caller makes no request. */
  const requireSelectedSource = (): boolean => {
    if (hasSourceIdInUrl(withSourceId('/'))) return true
    notify(t('analytics.codebase.impact.needsSource'), 'warning')
    return false
  }

  const codeSmellsReport = ref<CodeSmellsReportData | null>(null)
  const codeHealthScore = ref<CodeHealthScoreData | null>(null)
  const analyzingCodeSmells = ref(false)
  const codeSmellsAnalysisType = ref('')
  const exportingReport = ref(false)

  const codeSmellsProgressTitle = computed(() => {
    return codeSmellsAnalysisType.value === 'health'
      ? t('analytics.codebase.progress.calculatingHealth')
      : t('analytics.codebase.progress.analyzingSmells')
  })

  const smellsEndpoint = useFetchEndpoint<
    AnalyzeResponse,
    CodeSmellsReportData
  >(
    {
      path: '/api/code-intelligence/analyze',
      method: 'POST',
      scopeToSource: true,
      requireSource: true,
      body: () => ({
        exclude_dirs: [
          'node_modules',
          '.venv',
          '__pycache__',
          '.git',
          'archives',
        ],
        min_severity: 'low',
      }),
      pickData: (raw) => raw.report ?? null,
      onSuccess: (report) => {
        codeSmellsReport.value = report
      },
      // Preserve original behavior: a no-report response clears stale state.
      onNoData: () => {
        codeSmellsReport.value = null
      },
      label: 'Code smell analysis',
    },
    { withSourceId },
  )

  const healthEndpoint = useFetchEndpoint<
    CodeHealthScoreData,
    CodeHealthScoreData
  >(
    {
      path: '/api/code-intelligence/health-score',
      scopeToSource: true,
      requireSource: true,
      pickData: (raw) => raw,
      onSuccess: (data) => {
        codeHealthScore.value = data
      },
      onNoData: () => {
        codeHealthScore.value = null
      },
      label: 'Health score',
    },
    { withSourceId },
  )

  const runCodeSmellAnalysis = async () => {
    codeSmellsAnalysisType.value = 'smells'
    if (!requireSelectedSource()) return
    await runTimed(
      async () => {
        await smellsEndpoint.load()
        if (smellsEndpoint.error.value) {
          throw new Error(smellsEndpoint.error.value)
        }
      },
      (_result, responseTime) => {
        // CodeSmellsReportData is index-signatured; narrow the fields we
        // actually read from the /analyze backend contract.
        const report = codeSmellsReport.value as
          | ({ anti_patterns?: unknown[]; total_files?: number } & CodeSmellsReportData)
          | null
        const totalIssues = Array.isArray(report?.anti_patterns)
          ? report.anti_patterns.length
          : 0
        const filesAnalyzed = report?.total_files ?? 0
        notify(
          t('analytics.codebase.notify.codeSmellsFound', {
            count: totalIssues,
            files: filesAnalyzed,
            time: responseTime,
          }),
          totalIssues > 0 ? 'warning' : 'success',
        )
      },
      (message, responseTime) => {
        notify(
          t('analytics.codebase.notify.codeSmellsFailed', {
            error: message,
            time: responseTime,
          }),
          'error',
        )
      },
      { loadingRef: analyzingCodeSmells },
    )
  }

  const getCodeHealthScore = async () => {
    codeSmellsAnalysisType.value = 'health'
    if (!requireSelectedSource()) return
    await runTimed(
      async () => {
        await healthEndpoint.load()
        if (healthEndpoint.error.value) {
          throw new Error(healthEndpoint.error.value)
        }
      },
      (_result, responseTime) => {
        const h = codeHealthScore.value as
          | (CodeHealthScoreData & { total_issues?: number })
          | null
        const score = h?.health_score ?? 0
        const grade = h?.grade ?? 'N/A'
        const issues = h?.total_issues ?? 0
        notify(
          t('analytics.codebase.notify.healthScoreResult', {
            score,
            grade,
            issues,
            time: responseTime,
          }),
          score >= 70 ? 'success' : 'warning',
        )
      },
      (message, responseTime) => {
        notify(
          t('analytics.codebase.notify.healthScoreFailed', {
            error: message,
            time: responseTime,
          }),
          'error',
        )
      },
      { loadingRef: analyzingCodeSmells },
    )
  }

  // #24631: the run's own findings, in the shape the Code Smells section lists.
  const codeSmellsRunFindings = computed(() => {
    const report = codeSmellsReport.value as { anti_patterns?: Record<string, unknown>[] } | null
    return (report?.anti_patterns ?? []).map((p) => ({
      severity: String(p.severity ?? ''),
      description: String(p.description ?? ''),
      file_path: String(p.file_path ?? ''),
      line_number: p.line_number as number | undefined,
      suggestion: p.suggestion as string | undefined,
      smell_type: String(p.pattern_type ?? ''),
    }))
  })

  return {
    codeSmellsRunFindings,
    codeSmellsRunError: smellsEndpoint.error,
    codeHealthScoreError: healthEndpoint.error,
    canRunSourceScan: computed(() => Boolean(deps.sourceIdQuery.value.source_id)),
    codeSmellsReport,
    codeHealthScore,
    analyzingCodeSmells,
    codeSmellsAnalysisType,
    codeSmellsProgressTitle,
    exportingReport,
    runCodeSmellAnalysis,
    getCodeHealthScore,
  }
}
