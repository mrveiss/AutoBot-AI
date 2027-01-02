// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Vue Composable for Code Pattern Analysis API
 *
 * Issue #208: Provides reactive state and API integration for
 * code pattern detection and optimization features.
 *
 * Author: mrveiss
 */

import { ref, computed, onUnmounted, watch } from 'vue'
import { usePollingJob } from '@/composables/usePollingJob'
import { pickupLimit, taskWaitOptions } from '@/composables/taskWait'
import { failedRunMessage, genericPatternToSuggestion, keptPatternRun, type WithSkippedSteps } from '@/composables/analytics/patternRunNotes'
import { followGoingRun, type ResultTime } from '@/composables/analytics/resultTimes'
import { useExpansion } from '@/composables/useExpansion'
import appConfig from '@/config/AppConfig.js'
import { getConfig, getApiBase } from '@/config/ssot-config'
import apiClient from '@/utils/ApiClient'
import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { createLogger } from '@/utils/debugUtils'
import { extractErrorMessage } from '@/utils/errorExtract'
import { useBackgroundTask } from '@/composables/useBackgroundTask'
import { useLoadingState } from '@/composables/useLoadingState'
import { usePatternSourceScope } from '@/composables/usePatternSourceScope'
import { usePatternStorage } from '@/composables/usePatternStorage'
import { CLEAR_STUCK_FORBIDDEN_MESSAGE, forceClearStuck, isClearStuckForbidden } from '@/composables/usePatternClearStuck'

const logger = createLogger('usePatternAnalysis')
const CLEAR_STUCK_PATH = '/api/analytics/codebase/patterns/tasks/clear-stuck?force=true'

// Type definitions for Pattern Analysis
export interface CodeLocation {
  file_path: string
  start_line: number
  end_line: number
  function_name?: string
  class_name?: string
  line_count: number
}

export interface DuplicatePattern {
  pattern_type: string
  severity: string
  description: string
  locations: CodeLocation[]
  suggestion: string
  confidence: number
  similarity_score: number
  canonical_code: string
  code_reduction_potential: number
}

export interface RegexOpportunity {
  pattern_type: string
  severity: string
  description: string
  locations: CodeLocation[]
  suggestion: string
  confidence: number
  current_code: string
  suggested_regex: string
  performance_gain: string
  operations_replaced: string[]
}

export interface ComplexityHotspot {
  pattern_type: string
  severity: string
  description: string
  locations: CodeLocation[]
  suggestion: string
  confidence: number
  cyclomatic_complexity: number
  maintainability_index: number
  cognitive_complexity: number
  nesting_depth: number
  simplification_suggestions: string[]
}

export interface RefactoringSuggestion {
  title: string
  description: string
  pattern_type: string
  severity: string
  affected_locations: CodeLocation[]
  refactoring_type: string
  suggested_name: string
  code_template: string
  estimated_loc_reduction: number
  estimated_complexity_reduction: number
  estimated_effort: string
  confidence: number
  benefits: string[]
}

/** Generic pattern record from backend modularization/other analysis */
export interface GenericPattern {
  pattern_type: string
  severity: string
  description: string
  locations?: CodeLocation[]
  suggestion?: string
  confidence?: number
  [key: string]: unknown
}

export interface PatternAnalysisReport extends WithSkippedSteps {
  analysis_summary: {
    scan_path: string
    timestamp: string
    files_analyzed: number
    lines_analyzed: number
    duration_seconds: number
    total_patterns_found: number
    potential_loc_reduction: number
    complexity_score: string
  }
  pattern_counts: Record<string, number>
  severity_distribution: Record<string, number>
  duplicate_patterns: DuplicatePattern[]
  regex_opportunities: RegexOpportunity[]
  complexity_hotspots: ComplexityHotspot[]
  modularization_suggestions: GenericPattern[]
  other_patterns: GenericPattern[]
}

export interface PatternStorageStats {
  total_patterns: number
  pattern_type_distribution: Record<string, number>
  collection_name: string
}

export interface PartialResults {
  regex?: RegexOpportunity[]
  complexity?: ComplexityHotspot[]
  modularization?: GenericPattern[]
  other_patterns?: GenericPattern[]
  files_processed?: number
  total_files?: number
}

export interface AnalysisTaskStatus {
  task_id: string
  status: 'pending' | 'running' | 'completed' | 'failed'
  progress?: number
  current_step?: string
  result?: PatternAnalysisReport
  error?: string
  reason?: string  // orphaned, timeout, manual (#1250)
  partial_results?: PartialResults
}

/** Task list entry returned by the tasks endpoint */
export interface AnalysisTaskEntry {
  task_id: string
  status: string
  progress?: number
  created_at?: string
  [key: string]: unknown
}

/**
 * Composable for Code Pattern Analysis. #20513: the `/patterns/*` routes require
 * `source_id`; `withSourceId` supplies it, and with no source nothing is requested.
 */
export function usePatternAnalysis(withSourceId: (url: string) => string) {
  // Background task for pattern summary (#1332)
  const summaryTask = useBackgroundTask(
    `${getApiBase()}/analytics/codebase/patterns/summary`,
    `${getApiBase()}/analytics/codebase/patterns/summary/tasks/clear-stuck`
  )

  const { selectedSourceId, hasSource } = usePatternSourceScope(withSourceId)

  const { isLoading: loading, wrap } = useLoadingState()
  const analyzing = ref(false)
  const error = ref<string | null>(null)
  const wasInterrupted = ref(false)  // #1250: orphaned task detection
  const currentTaskId = ref<string | null>(null)
  const taskStatus = ref<AnalysisTaskStatus | null>(null)

  const analysisReport = ref<PatternAnalysisReport | null>(null)
  const duplicatePatterns = ref<DuplicatePattern[]>([])
  const regexOpportunities = ref<RegexOpportunity[]>([])
  const complexityHotspots = ref<ComplexityHotspot[]>([])
  const refactoringSuggestions = ref<RefactoringSuggestion[]>([])

  const reportTime = ref<ResultTime>()
  watch(analysisReport, () => (reportTime.value = reportTime.value?.error ? { error: reportTime.value.error } : undefined), { flush: 'sync' })
  function showReport(report: PatternAnalysisReport, time?: ResultTime) {
    analysisReport.value = report
    duplicatePatterns.value = report.duplicate_patterns || []
    regexOpportunities.value = report.regex_opportunities || []
    complexityHotspots.value = report.complexity_hotspots || []
    reportTime.value = time
  }

  const storageStats = ref<PatternStorageStats | null>(null)
  const { getStorageStats, clearStorage, getReport } = usePatternStorage({
    withSourceId, wrap, error, storageStats,
  })

  let _analyzeController: AbortController | null = null
  let _pollController: AbortController | null = null
  let gone = false // the page was left, as a change of source does
  let followed: Promise<boolean> | null = null // the followed run, which a start of the whole source joins
  let joined = false // such a start is waiting, so the run's end is told as a started run's
  let dropped: string | null = null // a followed run that a narrowed start replaced

  type Section = 'duplicates' | 'regex' | 'complexity' | 'refactoring'
  const { isExpanded: isSectionExpanded, toggle: toggleSection } = useExpansion<Section>()

  const totalPatterns = computed(() => {
    return (analysisReport.value?.analysis_summary?.total_patterns_found || 0)
  })

  const severityCounts = computed(() => {
    return analysisReport.value?.severity_distribution || {}
  })

  const hasResults = computed(() => {
    return analysisReport.value !== null
  })

  const getBackendUrl = async (): Promise<string> => {
    try {
      return await appConfig.getServiceUrl('backend')
    } catch {
      logger.warn('AppConfig failed, using SSOT config backend URL')
      return getConfig().backendUrl
    }
  }

  /**
   * Run full pattern analysis on the selected source, or a sub-path of it
   * (`subPath` is relative to the source root, #20513).
   */
  const analyzePatterns = async (
    subPath: string | undefined,
    options: {
      enableRegex?: boolean
      enableComplexity?: boolean
      enableDuplicates?: boolean
      similarityThreshold?: number
      runInBackground?: boolean
    } = {}
  ): Promise<boolean> => {
    const {
      enableRegex = true,
      enableComplexity = true,
      enableDuplicates = true,
      similarityThreshold = 0.8,
      runInBackground = true
    } = options

    if (followed && !subPath && enableRegex && enableComplexity && enableDuplicates) {
      joined = true
      return followed
    }
    if (followed) [followed, dropped] = [null, currentTaskId.value]
    const sourceId = selectedSourceId()
    if (!sourceId) {
      logger.debug('No source selected; skipping pattern analysis')
      return false
    }

    analyzing.value = true
    error.value = null
    wasInterrupted.value = false
    reportTime.value = undefined // what it said is not about this run

    _analyzeController?.abort()
    _analyzeController = new AbortController()
    const _analyzeSignal = _analyzeController.signal

    try {
      const backendUrl = await getBackendUrl()
      const postAnalyze = (background: boolean) => fetchWithAuth(`${backendUrl}/api/analytics/codebase/patterns/analyze`, { // fetchWithAuth retained: AbortController signal + response.status === 409 — exempt (#6256)
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          source_id: sourceId,
          ...(subPath ? { path: subPath } : {}),
          enable_regex_detection: enableRegex,
          enable_complexity_analysis: enableComplexity,
          enable_clone_detection: enableDuplicates,
          similarity_threshold: similarityThreshold,
          run_in_background: background
        }),
        signal: _analyzeSignal,
      })
      let response = await postAnalyze(runInBackground)

      // Issue #647: Handle 409 Conflict by clearing stuck tasks and retrying
      if (response.status === 409) {
        logger.info('Another analysis is running, attempting to clear stuck tasks...')
        // #18718: a refused clear (non-admin) is reported as such, never as "please wait".
        const clearResponse = await forceClearStuck(`${backendUrl}${CLEAR_STUCK_PATH}`, _analyzeSignal)
        if (clearResponse === null) throw new Error(CLEAR_STUCK_FORBIDDEN_MESSAGE)
        if (clearResponse.ok) {
          logger.info('Cleared stuck tasks:', await clearResponse.json())
          response = await postAnalyze(runInBackground)
        }
      }

      if (!response.ok) {
        const errorDetail = response.status === 409
          ? 'Another analysis is still running. Please wait for it to complete.'
          : `Analysis failed: ${response.statusText}`
        throw new Error(errorDetail)
      }

      const data = await response.json()

      if (runInBackground && data.task_id) {
        currentTaskId.value = data.task_id
        taskStatus.value = {
          task_id: data.task_id,
          status: 'pending'
        }
        const pollResult = await pollTaskStatus(data.task_id)

        // Auto-retry once if orphaned: clear stuck tasks and start fresh; a failed clear or retry is an error.
        if (pollResult === 'orphaned') {
          logger.info('Pattern task orphaned, clearing stuck tasks and retrying…')
          wasInterrupted.value = false
          error.value = null

          const clearResponse = await forceClearStuck(`${backendUrl}${CLEAR_STUCK_PATH}`, _analyzeSignal)
          if (clearResponse === null) throw new Error(CLEAR_STUCK_FORBIDDEN_MESSAGE)
          if (!clearResponse.ok) throw new Error(`Analysis failed: ${clearResponse.statusText}`)
          const retryResp = await postAnalyze(true)
          if (!retryResp.ok) throw new Error(`Analysis failed: ${retryResp.statusText}`)
          const retryData = await retryResp.json()
          if (retryData.task_id) {
            currentTaskId.value = retryData.task_id
            taskStatus.value = { task_id: retryData.task_id, status: 'pending' }
            await pollTaskStatus(retryData.task_id)
          }
        }

        return !error.value
      } else if (data.status === 'success' && data.report) {
        showReport(data.report)
        analyzing.value = false
        return true
      }

      throw new Error('Unexpected response format')
    } catch (e: unknown) {
      if (e instanceof DOMException && e.name === 'AbortError') { analyzing.value = false; return false }
      error.value = extractErrorMessage(e, 'Analysis failed')
      logger.error('Pattern analysis failed:', e)
      analyzing.value = false
      return false
    }
  }

  /**
   * Poll for background task status using usePollingJob for resilience.
   * Returns a Promise that resolves when the task completes or fails.
   * Transient fetch errors are retried — a single network glitch
   * does not kill the polling loop (up to MAX_CONSECUTIVE_ERRORS).
   */
  const pollTaskStatus = (
    taskId: string,
    onlyFollowed = false,
  ): Promise<'completed' | 'failed' | 'orphaned' | 'error'> => {
    const MAX_CONSECUTIVE_ERRORS = 5

    let consecutiveErrors = 0
    let resolved = false

    return new Promise<'completed' | 'failed' | 'orphaned' | 'error'>((resolve) => {
      const settle = (result: 'completed' | 'failed' | 'orphaned' | 'error') => {
        if (!resolved) { resolved = true; resolve(result) }
      }

      type PollResult = { done: boolean; outcome: 'completed' | 'failed' | 'orphaned' | 'error' | 'running' }

      const silent = () => onlyFollowed && !joined
      const unseenTooLong = pickupLimit(silent, (message) => { error.value = message; analyzing.value = false })
      const over = (): PollResult | null => (gone || taskId === dropped ? { done: true, outcome: 'error' } : null)
      const poller = usePollingJob<PollResult>(
        async () => {
          if (over()) return over()!
          try {
            const backendUrl = await getBackendUrl()
            _pollController?.abort()
            _pollController = new AbortController()
            const response = await fetchWithAuth( // fetchWithAuth retained: AbortController signal + partial-results streaming — exempt (#6256)
              `${backendUrl}/api/analytics/codebase/patterns/status/${taskId}`,
              { signal: _pollController.signal },
            )
            if (!response.ok) {
              throw new Error(`Status check failed: ${response.statusText}`)
            }
            const data: AnalysisTaskStatus = await response.json()
            if (over()) return over()! // a late answer of a run that another replaced
            consecutiveErrors = 0
            taskStatus.value = data
            if (unseenTooLong(data.status === 'pending')) return { done: true, outcome: 'error' }
            if (data.partial_results && data.status === 'running') {
              const pr = data.partial_results
              if (pr.regex?.length) regexOpportunities.value = pr.regex
              if (pr.complexity?.length) complexityHotspots.value = pr.complexity
              if (pr.modularization?.length || pr.other_patterns?.length) {
                // #9724: partial results stream loose GenericPattern rows; normalize them to the
                // RefactoringSuggestion shape the UI renders.
                refactoringSuggestions.value = [
                  ...(pr.modularization || []),
                  ...(pr.other_patterns || []),
                ].map(genericPatternToSuggestion)
              }
              const partialTotal =
                (pr.regex?.length || 0) +
                (pr.complexity?.length || 0) +
                (pr.modularization?.length || 0) +
                (pr.other_patterns?.length || 0)
              if (partialTotal > 0) {
                analysisReport.value = {
                  analysis_summary: {
                    scan_path: '',
                    timestamp: new Date().toISOString(),
                    files_analyzed: pr.files_processed || 0,
                    lines_analyzed: 0,
                    duration_seconds: 0,
                    total_patterns_found: partialTotal,
                    potential_loc_reduction: 0,
                    complexity_score: 'N/A',
                  },
                  pattern_counts: {},
                  severity_distribution: {},
                  duplicate_patterns: [],
                  regex_opportunities: pr.regex || [],
                  complexity_hotspots: pr.complexity || [],
                  modularization_suggestions: pr.modularization || [],
                  other_patterns: pr.other_patterns || [],
                }
                reportTime.value = undefined // the partial report replaced what it described
              }
            }

            if (data.status === 'completed' && data.result) {
              showReport(data.result)
              analyzing.value = false
              return { done: true, outcome: 'completed' }
            }

            if (data.status === 'failed') {
              const isOrphaned = data.reason === 'orphaned' || data.error?.includes('orphaned')
              if (isOrphaned) {
                wasInterrupted.value = true
                error.value = 'Previous analysis was interrupted by a server restart.'
              } else {
                error.value = failedRunMessage(data, 'Analysis failed')
              }
              analyzing.value = false
              return { done: true, outcome: isOrphaned ? 'orphaned' : 'failed' }
            }

            return { done: false, outcome: 'running' }
          } catch (e: unknown) {
            if (over()) return over()!
            if (e instanceof DOMException && e.name === 'AbortError') {
              analyzing.value = false
              return { done: true, outcome: 'error' }
            }
            consecutiveErrors++
            const msg = extractErrorMessage(e, 'Unknown poll error')
            logger.warn(
              `Task status poll error (${consecutiveErrors}/${MAX_CONSECUTIVE_ERRORS}): ${msg}`
            )
            if (consecutiveErrors >= MAX_CONSECUTIVE_ERRORS) {
              error.value = `Lost connection to backend after ${MAX_CONSECUTIVE_ERRORS} retries`
              analyzing.value = false
              return { done: true, outcome: 'error' }
            }
            return { done: false, outcome: 'running' }
          }
        },
        {
          ...taskWaitOptions((message) => { error.value = silent() ? null : message; analyzing.value = false; settle('error') }),
          isComplete: (r) => r.done,
          onDone: (r) => settle(r.outcome as 'completed' | 'failed' | 'orphaned' | 'error'),
        }
      )

      poller.start(taskId)
    })
  }

  /** Follow a full run that was going when the page was left (#20491). */
  const followRun = async (taskId: string): Promise<boolean> => {
    if (gone || analyzing.value || currentTaskId.value === taskId) return false
    analyzing.value = true
    currentTaskId.value = taskId
    joined = false
    const run = pollTaskStatus(taskId, true).then((outcome) => outcome === 'completed').finally(() => (followed = null))
    followed = run
    return !(await run) && !gone && taskId !== dropped // true: read the stored answer again
  }

  /** The kept full run, else the cached summary from ChromaDB (#208); `raise` for callers with no fallback to report a failed read (#17651). */
  const getCachedSummary = async (raise = false): Promise<boolean> => {
    try {
      const url = withSourceId('/api/analytics/codebase/patterns/cached-summary')
      if (!hasSource(url, 'cached pattern summary')) return false
      const kept = await keptPatternRun<PatternAnalysisReport>(selectedSourceId() || '')
      if (kept.report) showReport(kept.report, kept.time)
      else reportTime.value = kept.time
      void followGoingRun(kept.answer, followRun, () => getCachedSummary())
      if (kept.report) return true
      const data = await apiClient.get<Record<string, unknown>>(url)
      if (data.has_cached_data && (data.total_patterns as number) > 0) {
        analysisReport.value = {
          analysis_summary: {
            scan_path: '',
            timestamp: new Date().toISOString(),
            files_analyzed: (data.files_analyzed as number) || 0,
            lines_analyzed: 0,
            duration_seconds: 0,
            total_patterns_found: (data.total_patterns as number) || 0,
            potential_loc_reduction: (data.potential_loc_reduction as number) || 0,
            complexity_score: 'N/A'
          },
          pattern_counts: (data.pattern_type_distribution as Record<string, number>) || {},
          severity_distribution: (data.severity_distribution as Record<string, number>) || {},
          duplicate_patterns: [],
          regex_opportunities: [],
          complexity_hotspots: [],
          modularization_suggestions: [],
          other_patterns: []
        }
        return true
      }
      return false
    } catch (e: unknown) {
      if (raise) throw e
      logger.warn('Cached summary read failed, running the full analysis:', extractErrorMessage(e, 'unknown'))
      return false
    }
  }

  /**
   * Get quick pattern summary
   * First tries cached data, falls back to full analysis if no cache
   */
  const getSummary = async (path?: string): Promise<void> => {
    error.value = null
    await wrap(async () => {
      const hasCached = await getCachedSummary()
      if (hasCached) {
        return
      }

      // #1332: the sync GET /patterns/summary times out on large codebases, so the run is queued.
      const sourceId = selectedSourceId()
      if (!sourceId) return
      const query = { source_id: sourceId, ...(path ? { path } : {}) }
      const success = await summaryTask.start(undefined, query)

      if (!success) {
        throw new Error(summaryTask.error.value || 'Summary analysis failed')
      }

      const data = summaryTask.result.value
      if (data) {
        analysisReport.value = {
          analysis_summary: {
            scan_path: path || '',
            timestamp: new Date().toISOString(),
            files_analyzed: 0,
            lines_analyzed: 0,
            duration_seconds: 0,
            total_patterns_found: (data.total_patterns as number) || 0,
            potential_loc_reduction: (data.potential_loc_reduction as number) || 0,
            complexity_score: (data.complexity_score as string) || 'N/A'
          },
          pattern_counts: {},
          severity_distribution: {},
          duplicate_patterns: [],
          regex_opportunities: [],
          complexity_hotspots: [],
          modularization_suggestions: [],
          other_patterns: []
        }
      }
    }).catch((e: unknown) => {
      error.value = extractErrorMessage(e, 'Summary fetch failed')
      logger.error('Pattern summary fetch failed:', e)
    })
  }

  /**
   * Get duplicate patterns
   */
  const getDuplicates = async (
    path?: string,
    minSimilarity: number = 0.8,
    limit: number = 50
  ): Promise<void> => {
    error.value = null
    await wrap(async () => {
      const params = new URLSearchParams({
        min_similarity: minSimilarity.toString(),
        limit: limit.toString()
      })
      if (path) params.append('path', path)

      const url = withSourceId(`/api/analytics/codebase/patterns/duplicates?${params}`)
      if (!hasSource(url, 'duplicates')) return
      const data = await apiClient.get<{ status: string; duplicates?: DuplicatePattern[] }>(url)
      if (data.status === 'success') {
        duplicatePatterns.value = data.duplicates || []
      }
    }).catch((e: unknown) => {
      error.value = extractErrorMessage(e, 'Duplicates fetch failed')
      logger.error('Duplicate patterns fetch failed:', e)
    })
  }

  /**
   * Get regex optimization opportunities
   */
  const getRegexOpportunities = async (
    path?: string,
    limit: number = 50
  ): Promise<void> => {
    error.value = null
    await wrap(async () => {
      const params = new URLSearchParams({ limit: limit.toString() })
      if (path) params.append('path', path)

      const url = withSourceId(`/api/analytics/codebase/patterns/regex-opportunities?${params}`)
      if (!hasSource(url, 'regex-opportunities')) return
      const data = await apiClient.get<{ status: string; opportunities?: RegexOpportunity[] }>(url)
      if (data.status === 'success') {
        regexOpportunities.value = data.opportunities || []
      }
    }).catch((e: unknown) => {
      error.value = extractErrorMessage(e, 'Regex opportunities fetch failed')
      logger.error('Regex opportunities fetch failed:', e)
    })
  }

  /**
   * Get complexity hotspots
   */
  const getComplexityHotspots = async (
    path?: string,
    minComplexity: number = 10,
    limit: number = 50
  ): Promise<void> => {
    error.value = null
    await wrap(async () => {
      const params = new URLSearchParams({
        min_complexity: minComplexity.toString(),
        limit: limit.toString()
      })
      if (path) params.append('path', path)

      const url = withSourceId(`/api/analytics/codebase/patterns/complexity-hotspots?${params}`)
      if (!hasSource(url, 'complexity-hotspots')) return
      const data = await apiClient.get<{ status: string; hotspots?: ComplexityHotspot[] }>(url)
      if (data.status === 'success') {
        complexityHotspots.value = data.hotspots || []
      }
    }).catch((e: unknown) => {
      error.value = extractErrorMessage(e, 'Complexity hotspots fetch failed')
      logger.error('Complexity hotspots fetch failed:', e)
    })
  }

  /**
   * Get refactoring suggestions
   */
  const getRefactoringSuggestions = async (
    path?: string,
    maxSuggestions: number = 20
  ): Promise<void> => {
    error.value = null
    await wrap(async () => {
      const params = new URLSearchParams({ max_suggestions: maxSuggestions.toString() })
      if (path) params.append('path', path)

      const url = withSourceId(`/api/analytics/codebase/patterns/refactoring-suggestions?${params}`)
      if (!hasSource(url, 'refactoring-suggestions')) return
      const data = await apiClient.get<{ status: string; suggestions?: RefactoringSuggestion[] }>(url)
      if (data.status === 'success') {
        refactoringSuggestions.value = data.suggestions || []
      }
    }).catch((e: unknown) => {
      error.value = extractErrorMessage(e, 'Refactoring suggestions fetch failed')
      logger.error('Refactoring suggestions fetch failed:', e)
    })
  }

  /**
   * Reset all state
   */
  onUnmounted(() => {
    gone = true
    _analyzeController?.abort()
    _pollController?.abort()
  })

  const reset = (): void => {
    analyzing.value = false
    error.value = null
    wasInterrupted.value = false
    currentTaskId.value = null
    taskStatus.value = null
    analysisReport.value = null
    duplicatePatterns.value = []
    regexOpportunities.value = []
    complexityHotspots.value = []
    refactoringSuggestions.value = []
    storageStats.value = null
  }

  /**
   * Fast initial load - only loads summary and stats from cache
   * Issue #208: Optimized loading for already indexed data
   */
  const loadCachedData = async (): Promise<boolean> => {
    error.value = null
    return wrap(async () => {
      const [hasCachedSummary] = await Promise.all([getCachedSummary(true), getStorageStats()])

      return hasCachedSummary
    }).catch((e: unknown) => {
      error.value = extractErrorMessage(e, 'Failed to load cached pattern data')
      logger.error('Failed to load cached data:', e)
      return false
    })
  }

  /**
   * Load all data for a path
   */
  const loadAllData = async (path: string): Promise<void> => {
    await Promise.all([
      getSummary(path),
      getDuplicates(path),
      getRegexOpportunities(path),
      getComplexityHotspots(path),
      getRefactoringSuggestions(path),
      getStorageStats()
    ])
  }

  /**
   * Clear stuck analysis tasks
   * Issue #647: Manual recovery for stuck tasks
   */
  const clearStuckTasks = async (force: boolean = false): Promise<{ cleared: number; message: string; forbidden: boolean }> => {
    try {
      const result = await apiClient.post<{ cleared_count: number; message: string }>(
        `/api/analytics/codebase/patterns/tasks/clear-stuck?force=${force}`,
      )
      logger.info('Cleared stuck tasks:', result)
      return { cleared: result.cleared_count, message: result.message, forbidden: false }
    } catch (e: unknown) {
      // A refusal is its own result, never a successful no-op (#18718).
      if (isClearStuckForbidden(e)) return { cleared: 0, message: CLEAR_STUCK_FORBIDDEN_MESSAGE, forbidden: true }
      logger.error('Failed to clear stuck tasks:', e)
      throw e
    }
  }

  /**
   * List all analysis tasks
   * Issue #647: View task status for debugging
   */
  const listTasks = async (): Promise<{ total: number; running: number; tasks: AnalysisTaskEntry[] }> => {
    try {
      return await apiClient.get<{ total: number; running: number; tasks: AnalysisTaskEntry[] }>(
        '/api/analytics/codebase/patterns/tasks',
      )
    } catch (e: unknown) {
      logger.error('Failed to list tasks:', e)
      throw e
    }
  }

  return {
    loading,
    analyzing,
    error,
    wasInterrupted,
    currentTaskId,
    taskStatus,
    analysisReport,
    reportTime,
    duplicatePatterns,
    regexOpportunities,
    complexityHotspots,
    refactoringSuggestions,
    storageStats,
    isSectionExpanded,
    toggleSection,

    totalPatterns,
    severityCounts,
    hasResults,

    analyzePatterns,
    getSummary,
    getCachedSummary,
    getDuplicates,
    getRegexOpportunities,
    getComplexityHotspots,
    getRefactoringSuggestions,
    getStorageStats,
    clearStorage,
    getReport,
    reset,
    loadAllData,
    loadCachedData,
    clearStuckTasks,
    listTasks
  }
}

export default usePatternAnalysis
