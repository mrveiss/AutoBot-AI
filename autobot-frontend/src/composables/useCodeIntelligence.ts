// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Code Intelligence Composable
 * Issue #899 - Code Intelligence Tools
 */

import type { components } from '@/types/generated/api'
import { ref, computed, onMounted, getCurrentInstance } from 'vue'
import ApiClient from '@/utils/ApiClient'
import { useCachedSecurityScore } from '@/composables/analytics/useCachedSecurityScore'
import type { CachedSecurityScoreRaw } from '@/composables/analytics/codeIntelTypes'
import { createLogger } from '@/utils/debugUtils'
import { getApiBase } from '@/config/ssot-config'
import { useLatestRequest } from '@/composables/useLatestRequest'
import { sourceIdInUrl } from '@/utils/sourceIdInUrl'

const logger = createLogger('useCodeIntelligence')

// ===== Type Definitions =====

export interface CodeAnalysisRequest {
  code: string
  language?: string
  filename?: string
  include_suggestions?: boolean
}

export interface CodeAnalysisResult {
  id: string
  code: string
  language: string
  filename?: string
  metrics: CodeMetrics
  quality_score: number
  issues: CodeIssue[]
  suggestions: CodeSuggestion[]
  timestamp: string
}

export interface CodeMetrics {
  lines_of_code: number
  cyclomatic_complexity: number
  maintainability_index: number
  code_duplication_percent: number
  comment_ratio: number
  function_count: number
  class_count: number
}

export interface CodeIssue {
  severity: 'critical' | 'high' | 'medium' | 'low' | 'info'
  category: 'security' | 'quality' | 'style' | 'performance' | 'documentation'
  message: string
  line_number?: number
  column?: number
  suggestion?: string
}

export interface CodeSuggestion {
  id: string
  type: 'refactoring' | 'optimization' | 'security' | 'style' | 'documentation'
  priority: 'high' | 'medium' | 'low'
  title: string
  description: string
  before?: string
  after?: string
  impact: string
}

/** POST /api/code-intelligence/scan-file body (the generated contract; the handler sends it bare, #18744). */
export type CodeScanFileResult = components['schemas']['CodeIntelScanFileResultResponse']

export interface QualityScore {
  overall_score: number
  metrics: {
    complexity: number
    maintainability: number
    documentation: number
    testing: number
    security: number
  }
  grade: string
  /** The served score is a point-in-time value; no trend is reported. */
  trend?: 'improving' | 'stable' | 'declining'
}

/** Wire shape of GET /api/analytics/code/metrics/quality-score (bare JSON, codebase-wide). */
type CodebaseQualityScoreResponse = components['schemas']['AnalyticsCodeQualityScoreResponse']

function toQualityScore(raw: CodebaseQualityScoreResponse): QualityScore {
  const factor = (key: string): number => Number(raw.quality_factors?.[key] ?? 0)
  return {
    overall_score: raw.overall_score,
    grade: raw.grade,
    metrics: {
      complexity: factor('complexity'),
      maintainability: factor('maintainability'),
      documentation: factor('documentation'),
      testing: factor('test_coverage'),
      security: factor('security'),
    },
  }
}

export interface CodeHealthScore {
  health_score: number
  total_files: number
  issues_count: {
    critical: number
    high: number
    medium: number
    low: number
  }
  /** Not served today; shown only when present. */
  coverage_percent?: number
  technical_debt_hours?: number
  timestamp: string
}

/** Wire shape of GET /api/code-intelligence/health-score (bare JSON). */
type CodeHealthScoreResponse = components['schemas']['CodeIntelHealthScoreResultResponse']

export function toCodeHealthScore(raw: CodeHealthScoreResponse): CodeHealthScore {
  const count = (severity: string): number => Number(raw.severity_breakdown?.[severity] ?? 0)
  return {
    health_score: raw.health_score,
    total_files: raw.files_analyzed,
    issues_count: { critical: count('critical'), high: count('high'), medium: count('medium'), low: count('low') },
    timestamp: raw.timestamp,
  }
}

export interface AnalysisTrend {
  date: string
  quality_score: number
  health_score: number
  issues_count: number
}

export interface ComparisonResult {
  file1: string
  file2: string
  similarity_percent: number
  differences: {
    added_lines: number
    removed_lines: number
    modified_lines: number
  }
  quality_change: number
}

/** The cached-score payload; one definition, owned with the reader (#18907). */
export type SecurityScoreCached = CachedSecurityScoreRaw

export interface UseCodeIntelligenceOptions {
  autoFetch?: boolean
  /** Scopes the routes that require `source_id`: cached security score, health score, quality score. */
  withSourceId?: (url: string) => string
}

// ===== Composable Implementation =====

export function useCodeIntelligence(options: UseCodeIntelligenceOptions = {}) {
  const { autoFetch = false, withSourceId } = options

  // State
  const currentAnalysis = ref<CodeAnalysisResult | null>(null)
  const analysisHistory = ref<CodeAnalysisResult[]>([])
  const qualityScore = ref<QualityScore | null>(null)
  const healthScore = ref<CodeHealthScore | null>(null)
  const suggestions = ref<CodeSuggestion[]>([])
  const trends = ref<AnalysisTrend[]>([])
  const securityScoreCached = ref<SecurityScoreCached | null>(null)
  const isLoading = ref(false)
  // Counter-based concurrency: isLoading clears only when all concurrent analysis
  // operations finish. useLoadingState.wrap() does not support this — it clears
  // loading per-call, not per-set. Skip migrating this composable (#5880).
  const loadingCount = ref(0)
  const errors = ref<string[]>([])
  const error = computed<string | null>(() =>
    errors.value.length > 0 ? errors.value.join('; ') : null,
  )

  // ===== API Methods =====

  /** Increment loading counter and set isLoading flag. */
  function startLoading(): void {
    loadingCount.value++
    isLoading.value = true
  }

  /** Decrement loading counter and clear isLoading when all done. */
  function stopLoading(): void {
    loadingCount.value = Math.max(0, loadingCount.value - 1)
    if (loadingCount.value === 0) {
      isLoading.value = false
    }
  }

  async function analyzeCode(request: CodeAnalysisRequest): Promise<CodeAnalysisResult | null> {
    startLoading()
    try {
      const data = await ApiClient.post<CodeAnalysisResult>(`${getApiBase()}/code-intelligence/analyze`, request)
      currentAnalysis.value = data
      logger.debug('Code analysis complete:', data)
      return data
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Failed to analyze code'
      logger.error('Code analysis failed:', err)
      errors.value = [...errors.value, message]
      return null
    } finally {
      stopLoading()
    }
  }

  async function getAnalysis(analysisId: string): Promise<CodeAnalysisResult | null> {
    startLoading()
    try {
      const data = await ApiClient.get<CodeAnalysisResult>(`${getApiBase()}/code-intelligence/analysis/${analysisId}`)
      currentAnalysis.value = data
      logger.debug('Fetched analysis:', data)
      return data
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Failed to fetch analysis'
      logger.error('Failed to fetch analysis:', err)
      errors.value = [...errors.value, message]
      return null
    } finally {
      stopLoading()
    }
  }

  /** Codebase-wide quality score (admin); the server scores the last analysis, not a snippet. */
  async function getQualityScore(): Promise<QualityScore | null> {
    // The route requires source_id (#22198); without a scoper the call could only answer 422.
    if (!withSourceId) {
      logger.debug('Quality score skipped: no withSourceId supplied')
      return null
    }
    const sourceId = sourceIdInUrl(withSourceId('/'))
    if (!sourceId) {
      logger.debug('Quality score skipped: no source selected')
      return null
    }
    startLoading()
    try {
      // Typed contract call: source_id is a declared query param, not hand-built URL text.
      const raw = await ApiClient.call('get', '/api/analytics/code/metrics/quality-score', {
        query: { source_id: sourceId },
      })
      const data = toQualityScore(raw)
      qualityScore.value = data
      logger.debug('Quality score:', data)
      return data
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Failed to get quality score'
      logger.error('Failed to get quality score:', err)
      errors.value = [...errors.value, message]
      return null
    } finally {
      stopLoading()
    }
  }

  async function getSuggestions(code: string, language?: string): Promise<void> {
    startLoading()
    try {
      const data = await ApiClient.post<{ suggestions?: CodeSuggestion[] }>(`${getApiBase()}/code-intelligence/suggestions`, { code, language })
      suggestions.value = data.suggestions || []
      logger.debug('Fetched suggestions:', suggestions.value)
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Failed to fetch suggestions'
      logger.error('Failed to fetch suggestions:', err)
      errors.value = [...errors.value, message]
    } finally {
      stopLoading()
    }
  }

  async function getHealthScore(): Promise<void> {
    // The route requires source_id (#23164); without one the call could only answer 422.
    const sourceId = withSourceId ? sourceIdInUrl(withSourceId('/')) : ''
    if (!sourceId) {
      logger.debug('Health score skipped: no source selected')
      return
    }
    startLoading()
    try {
      const raw = await ApiClient.call('get', '/api/code-intelligence/health-score', { query: { source_id: sourceId } })
      // The generated type promises a DataResponse envelope this route never sends (#18744); drop the cast when fixed.
      healthScore.value = toCodeHealthScore(raw as unknown as CodeHealthScoreResponse)
      logger.debug('Health score:', healthScore.value)
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Failed to fetch health score'
      logger.error('Failed to fetch health score:', err)
      errors.value = [...errors.value, message]
    } finally {
      stopLoading()
    }
  }

  // The read is owned by useCachedSecurityScore (#18907); this wraps it for callers here.
  const cachedScore = useCachedSecurityScore({ withSourceId })

  let cachedScoreCallSeq = 0

  async function getSecurityScoreCached(): Promise<SecurityScoreCached | null> {
    // The route requires source_id (#20491); without a scoper the call could only answer 422.
    if (!withSourceId) {
      logger.debug('Cached security score skipped: no withSourceId supplied')
      return null
    }
    startLoading()
    try {
      const before = cachedScore.raw.value
      const callId = ++cachedScoreCallSeq
      await cachedScore.load()
      // A newer call aborted this one: its answer, or its error, is the newer call's.
      if (callId !== cachedScoreCallSeq) return null
      if (cachedScore.error.value) {
        errors.value = [...errors.value, cachedScore.error.value]
        return null
      }
      if (cachedScore.raw.value === before) return null // no answer recorded for this call
      securityScoreCached.value = cachedScore.raw.value
      return securityScoreCached.value
    } finally {
      stopLoading()
    }
  }

  async function compareCode(file1: string, file2: string): Promise<ComparisonResult | null> {
    startLoading()
    try {
      const data = await ApiClient.post<ComparisonResult>(`${getApiBase()}/code-intelligence/compare`, { file1, file2 })
      logger.debug('Comparison result:', data)
      return data
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Failed to compare code'
      logger.error('Failed to compare code:', err)
      errors.value = [...errors.value, message]
      return null
    } finally {
      stopLoading()
    }
  }

  // Same ownership rule as the history list: the newest request writes, and a delete revokes older ones.
  const trendsLatest = useLatestRequest()

  async function getTrends(days: number = 30): Promise<void> {
    startLoading()
    const token = trendsLatest.begin()
    try {
      const data = await ApiClient.call('get', '/api/code-intelligence/trends', { query: { days } })
      if (!trendsLatest.isCurrent(token)) return
      trends.value = data.trends || []
      logger.debug('Fetched trends:', trends.value)
    } catch (err) {
      if (!trendsLatest.isCurrent(token)) return // a superseded request's failure is not the current state's
      const message = err instanceof Error ? err.message : 'Failed to fetch trends'
      logger.error('Failed to fetch trends:', err)
      errors.value = [...errors.value, message]
    } finally {
      stopLoading()
    }
  }

  // Only the newest list request may write the list, and a delete revokes every list request sent before it.
  const historyLatest = useLatestRequest()

  async function getAnalysisHistory(limit: number = 50): Promise<void> {
    startLoading()
    const token = historyLatest.begin()
    try {
      const data = await ApiClient.get<{ analyses?: CodeAnalysisResult[] }>(`${getApiBase()}/code-intelligence/history?limit=${limit}`)
      if (!historyLatest.isCurrent(token)) return
      analysisHistory.value = data.analyses || []
      logger.debug('Fetched analysis history:', analysisHistory.value.length)
    } catch (err) {
      if (!historyLatest.isCurrent(token)) return // a superseded request's failure is not the current state's
      const message = err instanceof Error ? err.message : 'Failed to fetch history'
      logger.error('Failed to fetch history:', err)
      errors.value = [...errors.value, message]
    } finally {
      stopLoading()
    }
  }

  async function deleteAnalysis(analysisId: string): Promise<boolean> {
    startLoading()
    try {
      await ApiClient.delete<unknown>(`${getApiBase()}/code-intelligence/analysis/${analysisId}`)
      historyLatest.invalidate()
      trendsLatest.invalidate()
      analysisHistory.value = analysisHistory.value.filter(a => a.id !== analysisId)
      logger.debug('Deleted analysis:', analysisId)
      return true
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Failed to delete analysis'
      logger.error('Failed to delete analysis:', err)
      errors.value = [...errors.value, message]
      return false
    } finally {
      stopLoading()
    }
  }

  async function batchAnalyze(files: Array<{ code: string; filename: string; language?: string }>): Promise<CodeAnalysisResult[]> {
    startLoading()
    try {
      const data = await ApiClient.post<{ results?: CodeAnalysisResult[] }>(`${getApiBase()}/code-intelligence/batch-analyze`, { files })
      logger.debug('Batch analysis complete:', data.results?.length)
      return data.results || []
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Failed to batch analyze'
      logger.error('Failed to batch analyze:', err)
      errors.value = [...errors.value, message]
      return []
    } finally {
      stopLoading()
    }
  }

  /** Quick-scan one Python file by server-side path (admin, .py only). */
  async function scanFile(filePath: string): Promise<CodeScanFileResult | null> {
    startLoading()
    try {
      const data = await ApiClient.post<CodeScanFileResult>(`${getApiBase()}/code-intelligence/scan-file`, { file_path: filePath })
      logger.debug('File scan complete:', data.statistics)
      return data
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Failed to scan file'
      logger.error('Failed to scan file:', err)
      errors.value = [...errors.value, message]
      return null
    } finally {
      stopLoading()
    }
  }

  /** Clear all accumulated errors. */
  function clearErrors(): void {
    errors.value = []
  }

  // ===== Lifecycle =====

  if (getCurrentInstance()) {
    onMounted(() => {
      if (autoFetch) {
        clearErrors()
        Promise.all([
          getSecurityScoreCached(),
          getAnalysisHistory(),
        ])
      }
    })
  }

  return {
    // State
    currentAnalysis,
    analysisHistory,
    qualityScore,
    healthScore,
    securityScoreCached,
    suggestions,
    trends,
    isLoading,
    error,
    errors,

    // Methods
    analyzeCode,
    getAnalysis,
    getQualityScore,
    getSuggestions,
    getHealthScore,
    getSecurityScoreCached,
    getTrends,
    compareCode,
    getAnalysisHistory,
    deleteAnalysis,
    batchAnalyze,
    scanFile,
    clearErrors,
  }
}

export default useCodeIntelligence
