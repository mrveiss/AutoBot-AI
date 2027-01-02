// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Composable: useCrossLanguageAnalysis
 *
 * Cross-language consistency analysis: summary, details, full scan,
 * DTO mismatches, API contract mismatches, validation duplications,
 * and semantic pattern matches.
 *
 * Extracted from useSpecializedAnalysis (Issue #2372).
 * Migrated from hand-rolled fetchWithAuth to useFetchEndpoint (#5253)
 * using the `onResponse`, POST body factory, and path-parameterised
 * per-call patterns established in #5208 + #5235.
 */

import { ref, reactive, computed } from 'vue'
import { useFetchEndpoint } from '@/composables/api/useFetchEndpoint'
import { runTimed } from '@/composables/api/useTimedNotify'
import { useCrossLanguageScan } from './useCrossLanguageScan'
import { createLogger } from '@/utils/debugUtils'
import type {
  UseCodeIntelAnalysisDeps,
  CrossLanguageAnalysisResult,
  CrossLanguageSection,
  DTOMismatch,
  APIContractMismatch,
  ValidationDuplication,
  PatternMatch,
} from './codeIntelTypes'

const logger = createLogger('useCrossLanguageAnalysis')

interface CrossLanguageSummaryRaw {
  status: string
  summary?: Record<string, unknown>
  message?: string
  running_task_id?: string | null
  last_run_problem?: 'failed' | 'timed_out' | 'unfinished' | null
}

/** One followed scan: whether it may still write on the panel, and how its task ended. */
interface ScanRun {
  replaced: () => boolean
  elsewhere: () => boolean
  problem: string
}

function _mapCrossLanguageSummary(
  summary: Record<string, unknown>,
) {
  const files = summary.files_analyzed as
    | Record<string, number>
    | undefined
  const issues = summary.issues as
    | Record<string, number>
    | undefined
  const perf = summary.performance as
    | Record<string, number>
    | undefined
  return {
    analysis_id: summary.analysis_id,
    scan_timestamp: summary.scan_timestamp,
    python_files_analyzed: files?.python || 0,
    typescript_files_analyzed: files?.typescript || 0,
    vue_files_analyzed: files?.vue || 0,
    total_patterns: issues?.total || 0,
    critical_issues: issues?.critical || 0,
    high_issues: issues?.high || 0,
    medium_issues: issues?.medium || 0,
    low_issues: issues?.low || 0,
    dto_mismatches: [] as unknown[],
    validation_duplications: [] as unknown[],
    api_contract_mismatches: [] as unknown[],
    pattern_matches: [] as unknown[],
    analysis_time_ms: perf?.analysis_time_ms || 0,
    incomplete: (summary.incomplete as string[] | undefined) || [],
  }
}

/**
 * Fetch a single cross-language section (dto-mismatches / api-mismatches /
 * validation-duplications / semantic-matches). Each section is a GET with
 * a per-call path, so the endpoint instance is built inside the wrapper
 * (same pattern as useWorkflowTemplates.fetchTemplateDetail).
 *
 * Returns `null` when the read failed, which is not the same as `[]`.
 */
async function _fetchCrossLanguageSection(
  endpointPath: string,
  withSourceId: (url: string) => string,
  extractFn: (data: Record<string, unknown>) => unknown[],
): Promise<unknown[] | null> {
  const ep = useFetchEndpoint<Record<string, unknown>, unknown[]>(
    {
      path: `/api/analytics/codebase/cross-language/${endpointPath}`,
      scopeToSource: true,
      requireSource: true,
      pickData: (data) =>
        data.status === 'success' ? extractFn(data) : [],
      label: `Cross-language ${endpointPath}`,
    },
    { withSourceId },
  )
  await ep.load()
  return ep.error.value ? null : (ep.data.value ?? [])
}

export function useCrossLanguageAnalysis(deps: UseCodeIntelAnalysisDeps) {
  const { withSourceId, t, notify } = deps

  const crossLanguageAnalysis = ref<CrossLanguageAnalysisResult | null>(null)
  const expandedCrossLanguageGroups = reactive({
    dtoMismatches: false,
    apiMismatches: false,
    validationDups: false,
    semanticMatches: false,
  })

  // --- The scan task (#22612) ----------------------------------------------

  const scan = useCrossLanguageScan(withSourceId)
  const scanning = ref(false)
  const scanError = ref('')
  let runningTaskId: string | null = null
  let endedTaskId: string | null = null
  let tracking: { source: string; done: Promise<unknown> } | null = null
  let latestRun = 0
  let scanLost = false // the shown scan error says only that the state is not known
  const lastRunProblem = ref<CrossLanguageSummaryRaw['last_run_problem']>(null)

  // --- Summary endpoint (#5253) --------------------------------------------

  const summaryEndpoint = useFetchEndpoint<
    CrossLanguageSummaryRaw,
    Record<string, unknown>
  >(
    {
      path: '/api/analytics/codebase/cross-language/summary',
      scopeToSource: true,
      requireSource: true,
      pickData: (r) => {
        runningTaskId = r.running_task_id ?? null
        lastRunProblem.value = r.last_run_problem ?? null
        return r.status === 'success' && r.summary ? r.summary : null
      },
      onNoData: () => {
        crossLanguageAnalysis.value = null
        logger.info('Cross-language analysis: No cached data available')
      },
      onResponse: async (response) => {
        const text = await response.text().catch(() => '')
        return `Status ${response.status}${text ? `: ${text}` : ''}`
      },
      label: 'Cross-language summary',
    },
    { withSourceId },
  )

  const loadingDetails = ref(false)
  const loadingCrossLanguage = computed(
    () => scanning.value || summaryEndpoint.loading.value || loadingDetails.value,
  )
  /** What the panel says about a scan that ended without a result. */
  const scanProblem = (outcome: 'failed' | 'timedOut' | 'forbidden' | 'lost'): string => {
    if (outcome === 'lost') return t('analytics.codebase.crossLanguage.scanLost')
    if (outcome === 'forbidden') return t('common.permissionDenied.message')
    const failed = t('analytics.codebase.crossLanguage.scanFailed')
    return outcome === 'timedOut' ? `${failed} (${t('systemStatus.state.timeout')})` : failed
  }

  /** A run that ended badly while nobody followed it (the summary says which). */
  const lastRunText = computed(() => {
    if (scanning.value || !lastRunProblem.value) return ''
    if (lastRunProblem.value === 'unfinished') return t('analytics.codebase.crossLanguage.scanUnfinished')
    return scanProblem(lastRunProblem.value === 'timed_out' ? 'timedOut' : 'failed')
  })
  const readError = computed(() =>
    summaryEndpoint.error.value
      ? t('analytics.codebase.sectionLoadFailed', { error: summaryEndpoint.error.value })
      : '',
  )
  /** A full sentence in every case: the panel shows it as it is. */
  const crossLanguageError = computed(() => scanError.value || readError.value || lastRunText.value)

  const fillDetails = async (analysis: CrossLanguageAnalysisResult) => {
    try {
      const previous = crossLanguageAnalysis.value
      const unread: CrossLanguageSection[] = []
      // A list that could not be read keeps the one on screen, and is named as unread.
      const read = async (
        section: CrossLanguageSection,
        path: string,
        extract: (data: Record<string, unknown>) => unknown[],
      ): Promise<unknown[]> => {
        const rows = await _fetchCrossLanguageSection(path, withSourceId, extract)
        if (rows === null) unread.push(section)
        return rows ?? previous?.[section] ?? []
      }

      analysis.dto_mismatches = (await read(
        'dto_mismatches',
        'dto-mismatches',
        (d) => (d.mismatches as unknown[]) || [],
      )) as DTOMismatch[]

      analysis.api_contract_mismatches = (await read(
        'api_contract_mismatches',
        'api-mismatches',
        (d) => {
          const orphaned = ((d.orphaned as unknown[]) || []).map((m) => ({
            ...(m as Record<string, unknown>),
            mismatch_type: 'orphaned_endpoint',
          }))
          const missing = ((d.missing as unknown[]) || []).map((m) => ({
            ...(m as Record<string, unknown>),
            mismatch_type: 'missing_endpoint',
          }))
          return [...missing, ...orphaned]
        },
      )) as APIContractMismatch[]

      analysis.validation_duplications = (await read(
        'validation_duplications',
        'validation-duplications',
        (d) => (d.duplications as unknown[]) || [],
      )) as ValidationDuplication[]

      analysis.pattern_matches = (await read(
        'pattern_matches',
        'semantic-matches?min_similarity=0.7&limit=20',
        (d) => (d.matches as unknown[]) || [],
      )) as PatternMatch[]
      analysis.unread_sections = unread
    } catch (error: unknown) {
      logger.warn('Failed to load some cross-language details:', error)
    }
  }

  // #24631: the result is assigned once, with its details; the last one stays until then.
  const showSummary = async (summary: Record<string, unknown>) => {
    const next = _mapCrossLanguageSummary(summary) as CrossLanguageAnalysisResult
    loadingDetails.value = true
    try {
      await fillDetails(next)
      crossLanguageAnalysis.value = next
    } finally {
      loadingDetails.value = false
    }
  }

  /** Reads the stored result; a failed read is thrown, and shows through `crossLanguageError`. */
  const readSummary = async () => {
    // A failed scan belongs to the source it ran for, not to the one read now.
    if (tracking?.source !== withSourceId('')) scanError.value = ''
    runningTaskId = null // the next summary names its own
    lastRunProblem.value = null
    await summaryEndpoint.load()
    if (summaryEndpoint.error.value) {
      throw new Error(summaryEndpoint.error.value)
    }
    if (scanLost) scanError.value = '' // this read says what the state is
    if (summaryEndpoint.data.value) await showSummary(summaryEndpoint.data.value)
  }

  /** A run started elsewhere, or before a reload: show it and follow it. */
  const followRunning = () => {
    if (runningTaskId && runningTaskId !== endedTaskId) {
      const taskId = runningTaskId
      void trackScan(async () => taskId)
    }
  }

  const getCrossLanguageAnalysis = () =>
    runTimed(
      readSummary,
      async (_result, responseTime) => {
        if (!summaryEndpoint.data.value) return // no-data path already logged
        const issues = summaryEndpoint.data.value.issues as
          | Record<string, number>
          | undefined
        notify(
          t('analytics.codebase.notify.crossLanguageResult', {
            total: issues?.total || 0,
            critical: issues?.critical || 0,
            high: issues?.high || 0,
            time: responseTime,
          }),
          'success',
        )
      },
      (message, responseTime) => {
        notify(
          t('analytics.codebase.notify.crossLanguageFailed', {
            error: message,
            time: responseTime,
          }),
          'error',
        )
      },
    ).then(followRunning)

  // --- Run full analysis (POST) --------------------------------------------

  interface AnalyzeScanRaw {
    status: string
    task_id?: string
  }

  const runAnalyzeEndpoint = useFetchEndpoint<AnalyzeScanRaw, string>(
    {
      path: '/api/analytics/codebase/cross-language/analyze',
      method: 'POST',
      scopeToSource: true,
      requireSource: true,
      body: () => ({ use_llm: true, use_cache: true }),
      pickData: (r) => r.task_id ?? null,
      onResponse: async (response) => {
        const text = await response.text().catch(() => '')
        return `Status ${response.status}${text ? `: ${text}` : ''}`
      },
      label: 'Cross-language analyze',
    },
    { withSourceId },
  )

  const startScan = async (): Promise<string> => {
    await runAnalyzeEndpoint.load()
    const taskId = runAnalyzeEndpoint.data.value
    if (runAnalyzeEndpoint.error.value || !taskId) {
      throw new Error(
        runAnalyzeEndpoint.error.value || t('analytics.codebase.crossLanguage.scanFailed'),
      )
    }
    return taskId
  }

  const newScanRun = (source: string): ScanRun => {
    const number = ++latestRun
    // A scan writes on the panel only while it is the latest one and its source is still read.
    return { replaced: () => number !== latestRun, elsewhere: () => withSourceId('') !== source, problem: '' }
  }

  const showScanStarting = () => {
    scanning.value = true
    scanError.value = ''
    scanLost = false
    lastRunProblem.value = null
  }

  /** Follow the task *begin* names; throws when it ended without a result. */
  const followScan = async (run: ScanRun, begin: () => Promise<string>) => {
    const taskId = await begin()
    if (run.replaced() || run.elsewhere()) return 'stopped' as const
    const outcome = await scan.follow(taskId)
    scanLost = outcome === 'lost' // its task may still run: a later read follows it again
    if (outcome !== 'stopped' && !scanLost) endedTaskId = taskId
    if (outcome === 'stopped' || outcome === 'completed') return outcome
    run.problem = scanProblem(outcome)
    throw new Error(run.problem)
  }

  const onScanEnded = async (run: ScanRun, outcome: 'completed' | 'stopped', time: number) => {
    if (!run.replaced()) scanning.value = false // not when another source's scan replaced this one
    if (outcome === 'stopped') return
    notify(t('analytics.codebase.notify.crossLanguageScanComplete', { time }), 'success')
    await getCrossLanguageAnalysis()
  }

  const onScanFailed = (run: ScanRun, error: string, time: number) => {
    if (run.replaced()) return
    scanning.value = false
    if (run.elsewhere()) return
    scanError.value = run.problem || t('analytics.codebase.crossLanguage.scanFailed')
    notify(t('analytics.codebase.notify.crossLanguageScanFailed', { error, time }), 'error')
  }

  /** Show the scan as running until its task ends; a failed or lost one stays on screen. */
  const trackScan = (begin: () => Promise<string>): Promise<unknown> => {
    // Asked again while this source's scan runs ("Analyze all" during a scan): the same one.
    const source = withSourceId('')
    if (scanning.value && tracking?.source === source) return tracking.done
    const run = newScanRun(source)
    showScanStarting()
    const done = runTimed(
      () => followScan(run, begin),
      (outcome, time) => onScanEnded(run, outcome, time),
      (message, time) => onScanFailed(run, message, time),
    )
    tracking = { source, done }
    return done
  }

  const runCrossLanguageAnalysis = () => trackScan(startScan)

  /** The panel's Retry: a scan that failed is run again, else the results are re-read. */
  const retryCrossLanguage = () =>
    scanError.value || lastRunProblem.value ? runCrossLanguageAnalysis() : getCrossLanguageAnalysis()

  // The stored result without a toast, for Refresh All.
  const loadStoredCrossLanguage = async () => {
    try {
      await readSummary()
    } catch (error: unknown) {
      logger.warn('Cross-language result could not be read:', error) // the panel says so
      return
    }
    followRunning()
  }

  const getCrossLanguageSeverityClass = (severity: string): string => {
    switch (severity?.toLowerCase()) {
      case 'critical':
        return 'critical'
      case 'high':
        return 'warning'
      case 'medium':
        return 'info'
      case 'low':
        return 'success'
      default:
        return 'info'
    }
  }

  return {
    crossLanguageAnalysis,
    loadingCrossLanguage,
    crossLanguageError,
    expandedCrossLanguageGroups,
    getCrossLanguageAnalysis,
    runCrossLanguageAnalysis,
    retryCrossLanguage,
    loadingFullScan: scanning,
    loadStoredCrossLanguage,
    getCrossLanguageSeverityClass,
  }
}
